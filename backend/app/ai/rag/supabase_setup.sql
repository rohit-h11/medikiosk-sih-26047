-- 1. Enable the pgvector extension to work with embeddings
CREATE EXTENSION IF NOT EXISTS vector;

-- 2. Create the main table to store the RAG chunks and their vector embeddings
CREATE TABLE patient_structured_vectors (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    
    patient_id TEXT NOT NULL,
    document_id TEXT, -- Made optional since our OCR JSON might not always have one
    
    category TEXT, -- Example: 'clinical_summary', 'medications', 'ayurvedic_assessment'
    content TEXT NOT NULL, -- The actual markdown chunk with the header attached
    
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb, -- Store the original raw chunk metadata
    
    encounter_date DATE, -- Stored as an actual SQL Date for efficient filtering/recency decay
    
    -- The actual vector embedding (384 dimensions for all-MiniLM-L6-v2)
    embedding VECTOR(384) NOT NULL,
    
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 3. Create Vector Index (HNSW with Cosine Distance) for fast similarity search
CREATE INDEX idx_patient_vectors_embedding_hnsw
ON patient_structured_vectors
USING hnsw (embedding vector_cosine_ops);

-- 4. Create standard indexes to make filtering lightning fast before vector search
CREATE INDEX idx_patient_vectors_patient ON patient_structured_vectors (patient_id);
CREATE INDEX idx_patient_vectors_patient_date ON patient_structured_vectors (patient_id, encounter_date);
CREATE INDEX idx_patient_vectors_patient_category ON patient_structured_vectors (patient_id, category);

-- 5. Create the Hybrid Retrieval Function (RPC) that Supabase/PostgREST can call directly
CREATE OR REPLACE FUNCTION match_patient_history(
    p_patient_id TEXT,
    p_query_embedding VECTOR(384),
    p_top_k INT DEFAULT 5,
    p_similarity_threshold REAL DEFAULT 0.40,
    p_category TEXT DEFAULT NULL,
    p_start_date DATE DEFAULT NULL,
    p_end_date DATE DEFAULT NULL,
    p_use_recency BOOLEAN DEFAULT TRUE
)
RETURNS TABLE (
    id UUID,
    patient_id TEXT,
    category TEXT,
    content TEXT,
    metadata JSONB,
    encounter_date DATE,
    similarity REAL,
    recency REAL,
    final_score REAL
)
LANGUAGE SQL
AS $$
WITH candidates AS (
    -- Step A: Filter by patient and optional filters, and calculate semantic similarity
    SELECT
        v.*,
        1 - (v.embedding <=> p_query_embedding) AS similarity
    FROM patient_structured_vectors v
    WHERE v.patient_id = p_patient_id
      AND (p_category IS NULL OR v.category = p_category)
      AND (p_start_date IS NULL OR v.encounter_date >= p_start_date)
      AND (p_end_date IS NULL OR v.encounter_date <= p_end_date)
),
scored AS (
    -- Step B: Keep only chunks that pass the similarity threshold and calculate temporal decay (recency)
    SELECT
        c.*,
        CASE
            WHEN c.encounter_date IS NULL THEN 0.0
            ELSE
                1.0 / (
                    1.0 +
                    GREATEST(
                        0.0,
                        ((CURRENT_DATE - c.encounter_date)::REAL / 365.25)
                    )
                )
        END::REAL AS recency
    FROM candidates c
    WHERE c.similarity >= p_similarity_threshold
)
-- Step C: Combine the semantic similarity and recency into a final score, sort, and return Top K
SELECT
    s.id,
    s.patient_id,
    s.category,
    s.content,
    s.metadata,
    s.encounter_date,
    s.similarity::REAL,
    s.recency::REAL,
    (
        CASE
            WHEN p_use_recency
            THEN (0.80 * s.similarity + 0.20 * s.recency)
            ELSE s.similarity
        END
    )::REAL AS final_score
FROM scored s
ORDER BY final_score DESC
LIMIT GREATEST(1, LEAST(p_top_k, 20));
$$;

-- Hybrid, complaint-focused search for the interview's patient-history context.
-- Safe to re-run; this adds a search index and function without changing records.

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
