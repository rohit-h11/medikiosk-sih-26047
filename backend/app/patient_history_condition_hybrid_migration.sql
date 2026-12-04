-- Apply after patient_history_migration.sql to enable hybrid Condition filtering.
BEGIN;
SET LOCAL search_path = public, extensions;

-- Replace the first version of the RPC so the Condition facet can use a
-- separate embedding from the free-text search box.
DROP FUNCTION IF EXISTS public.search_patient_documents(text,text,jsonb,text,int,vector,boolean,real);

CREATE OR REPLACE FUNCTION public.search_patient_documents(
    p_patient_id text, p_query text, p_filters jsonb, p_order text,
    p_offset int, p_embedding vector(384), p_keywords boolean,
    p_condition_embedding vector(384) DEFAULT NULL,
    p_min_similarity real DEFAULT 0.35
)
RETURNS jsonb
LANGUAGE sql STABLE SECURITY INVOKER SET search_path = public, extensions
AS $$
WITH scoped AS MATERIALIZED (
    SELECT d.* FROM public.patient_history_documents d
    WHERE d.patient_id = p_patient_id
      AND (p_filters->>'kind' IS NULL OR d.kind = p_filters->>'kind')
      AND (p_filters->>'start' IS NULL OR d.record_date >= (p_filters->>'start')::date)
      AND (p_filters->>'end' IS NULL OR d.record_date <= (p_filters->>'end')::date)
      AND (coalesce(p_filters->>'facility', '') = '' OR
           strpos(lower(d.facility), lower(p_filters->>'facility')) > 0)
      AND (nullif(btrim(coalesce(p_filters->>'condition', '')), '') IS NULL OR
           strpos(lower(jsonb_path_query_array(d.details, '$.diagnoses[*].condition')::text),
                  lower(btrim(p_filters->>'condition'))) > 0 OR
           EXISTS (
               SELECT 1 FROM public.document_ocr_extractions e
               WHERE e.id = d.extraction_id AND e.patient_id = p_patient_id
                 AND to_tsvector('simple'::regconfig,
                     coalesce(e.raw_extracted_text, '') || ' ' || coalesce(e.structured_data->>'raw_text', '')
                     || ' ' || coalesce(e.structured_data->>'lab_investigations', '')
                     || ' ' || coalesce(e.structured_data->>'medications', '')
                     || ' ' || coalesce(e.structured_data->>'diagnoses', '')
                     || ' ' || coalesce(e.structured_data->>'clinic_or_hospital', '')
                 ) @@ plainto_tsquery('simple'::regconfig, btrim(p_filters->>'condition'))
           ) OR
           (d.source_type = 'interview' AND
             (strpos(lower(d.ocr_text), lower(btrim(p_filters->>'condition'))) > 0 OR
              to_tsvector('simple'::regconfig, coalesce(d.ocr_text, ''))
                @@ plainto_tsquery('simple'::regconfig, btrim(p_filters->>'condition')))) OR
           (p_condition_embedding IS NOT NULL AND EXISTS (
               SELECT 1 FROM public.patient_structured_vectors cv
               WHERE cv.patient_id = p_patient_id
                 AND ((d.source_type = 'document' AND cv.document_id = d.id::text)
                   OR (d.source_type = 'interview' AND cv.id = d.vector_id))
                 AND 1 - (cv.embedding <=> p_condition_embedding) >= p_min_similarity
           )))
      AND (coalesce(p_filters->>'test', '') = '' OR
           strpos(lower(jsonb_path_query_array(d.details, '$.lab_investigations[*].test_name')::text),
                  lower(p_filters->>'test')) > 0)
      AND (coalesce(p_filters->>'medicine', '') = '' OR
           strpos(lower(concat_ws(' ', jsonb_path_query_array(d.details, '$.medications[*].name')::text,
                jsonb_path_query_array(d.details, '$.medications[*].generic_name')::text,
                jsonb_path_query_array(d.details, '$.medications[*].brand_name')::text)),
                  lower(p_filters->>'medicine')) > 0 OR
           to_tsvector('simple', d.ocr_text) @@ phraseto_tsquery('simple', p_filters->>'medicine'))
),
keywords AS (
    SELECT plainto_tsquery('simple', p_query) AS words,
           phraseto_tsquery('simple', p_query) AS phrase
    WHERE p_keywords AND p_query <> ''
),
lexical_matches AS (
    SELECT d.id, k.phrase @@ to_tsvector('simple', concat_ws(' ',
               jsonb_path_query_array(d.details, '$.lab_investigations[*].test_name')::text,
               jsonb_path_query_array(d.details, '$.medications[*].name')::text,
               jsonb_path_query_array(d.details, '$.medications[*].generic_name')::text,
               jsonb_path_query_array(d.details, '$.medications[*].brand_name')::text
           )) AS exact,
           ts_rank_cd(f.text, k.words) AS score,
           ts_headline('simple',
               left(concat_ws(' ', d.ocr_text, d.details->>'lab_investigations',
                   d.details->>'medications', d.details->>'diagnoses'), 12000),
               k.words, 'StartSel=[,StopSel=],MaxWords=20,MinWords=8,MaxFragments=1') AS snippet
    FROM keywords k CROSS JOIN public.document_ocr_extractions e
    JOIN scoped d ON d.extraction_id = e.id AND e.patient_id = p_patient_id
    CROSS JOIN LATERAL (SELECT to_tsvector('simple'::regconfig,
        coalesce(e.raw_extracted_text, '') || ' ' || coalesce(e.structured_data->>'raw_text', '')
        || ' ' || coalesce(e.structured_data->>'lab_investigations', '')
        || ' ' || coalesce(e.structured_data->>'medications', '')
        || ' ' || coalesce(e.structured_data->>'diagnoses', '')
        || ' ' || coalesce(e.structured_data->>'clinic_or_hospital', '')) AS text) f
    WHERE f.text @@ k.words
    UNION ALL
    SELECT d.id, k.phrase @@ f.text AS exact,
           ts_rank_cd(f.text, k.words) AS score,
           ts_headline('simple', left(d.ocr_text, 12000), k.words,
               'StartSel=[,StopSel=],MaxWords=20,MinWords=8,MaxFragments=1') AS snippet
    FROM keywords k JOIN scoped d ON d.source_type = 'interview'
    CROSS JOIN LATERAL (SELECT to_tsvector('simple'::regconfig, coalesce(d.ocr_text, '')) AS text) f
    WHERE f.text @@ k.words
),
semantic_matches AS (
    SELECT DISTINCT ON (d.id) d.id, (1 - (v.embedding <=> p_embedding)) AS score,
           left(regexp_replace(v.content, '^\[[^]]*\]\s*', ''), 280) AS snippet
    FROM scoped d JOIN public.patient_structured_vectors v
        ON v.patient_id = p_patient_id AND (
            (d.source_type = 'document' AND v.document_id = d.id::text)
            OR (d.source_type = 'interview' AND v.id = d.vector_id)
        )
    WHERE p_query <> '' AND p_embedding IS NOT NULL
      AND 1 - (v.embedding <=> p_embedding) >= p_min_similarity
    ORDER BY d.id, v.embedding <=> p_embedding, v.id
),
lexical AS (
    SELECT l.*, row_number() OVER (ORDER BY exact DESC, score DESC, id) AS rank
    FROM lexical_matches l
),
semantic AS (
    SELECT s.*, row_number() OVER (ORDER BY score DESC, id) AS rank
    FROM semantic_matches s
),
ranked AS (
    SELECT d.id, d.document_type, d.kind, d.ocr_status, d.record_date, d.facility,
           d.details, d.created_at, d.title,
           coalesce(nullif(l.snippet, ''), v.snippet, left(d.ocr_text, 280)) AS snippet,
           (CASE WHEN l.rank IS NULL THEN 0 ELSE 1.0/(60+l.rank) END
            + CASE WHEN l.exact THEN 1.0/60 ELSE 0 END
            + CASE WHEN v.rank IS NULL THEN 0 ELSE 1.0/(60+v.rank) END) AS score
    FROM scoped d
    LEFT JOIN lexical l ON l.id = d.id
    LEFT JOIN semantic v ON v.id = d.id
    WHERE p_query = '' OR l.id IS NOT NULL OR v.id IS NOT NULL
    ORDER BY CASE WHEN p_order = 'relevance' THEN
        (CASE WHEN l.rank IS NULL THEN 0 ELSE 1.0/(60+l.rank) END
            + CASE WHEN l.exact THEN 1.0/60 ELSE 0 END
            + CASE WHEN v.rank IS NULL THEN 0 ELSE 1.0/(60+v.rank) END)
        END DESC NULLS LAST,
        CASE WHEN p_order = 'oldest' THEN d.record_date END ASC NULLS LAST,
        CASE WHEN p_order <> 'oldest' THEN d.record_date END DESC NULLS LAST,
        d.created_at DESC, d.id DESC
    OFFSET p_offset LIMIT 26
)
SELECT jsonb_build_object(
    'items', coalesce((SELECT jsonb_agg(to_jsonb(r) ORDER BY
        CASE WHEN p_order = 'relevance' THEN r.score END DESC NULLS LAST,
        CASE WHEN p_order = 'oldest' THEN r.record_date END ASC NULLS LAST,
        CASE WHEN p_order <> 'oldest' THEN r.record_date END DESC NULLS LAST,
        r.created_at DESC, r.id DESC) FROM ranked r), '[]'::jsonb),
    'years', CASE WHEN p_offset = 0 THEN coalesce((
        SELECT jsonb_agg(y ORDER BY y DESC) FROM (
            SELECT DISTINCT extract(year FROM record_date)::int AS y
            FROM public.patient_history_documents
            WHERE patient_id = p_patient_id AND record_date IS NOT NULL
        ) years
    ), '[]'::jsonb) ELSE '[]'::jsonb END
);
$$;

REVOKE ALL ON FUNCTION public.search_patient_documents(text,text,jsonb,text,int,vector,boolean,vector,real)
    FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.search_patient_documents(text,text,jsonb,text,int,vector,boolean,vector,real)
    TO service_role;

NOTIFY pgrst, 'reload schema';


COMMIT;

