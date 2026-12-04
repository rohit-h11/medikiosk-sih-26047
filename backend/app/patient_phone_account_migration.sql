-- Patient phone/password accounts.
-- Run once in Supabase SQL Editor before using patient account creation/sign-in.
-- Supabase Auth stores the password; this table links an Auth user to existing
-- medical history and stores the private profile-photo storage path.

ALTER TABLE public.patients
    ADD COLUMN IF NOT EXISTS auth_user_id uuid REFERENCES auth.users(id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS phone_e164 text,
    ADD COLUMN IF NOT EXISTS photo_url text;

-- Normalize existing Indian phone values so an account can attach to an existing
-- patient row and keep all of that patient's medical-history links.
WITH normalized AS (
    SELECT
        id,
        regexp_replace(coalesce(phone, ''), '[^0-9]', '', 'g') AS digits
    FROM public.patients
)
UPDATE public.patients AS p
SET phone_e164 = CASE
    WHEN length(n.digits) = 10 AND substring(n.digits, 1, 1) IN ('6', '7', '8', '9')
        THEN '+91' || n.digits
    WHEN length(n.digits) = 12 AND left(n.digits, 2) = '91'
        THEN '+' || n.digits
    ELSE NULL
END
FROM normalized AS n
WHERE p.id = n.id
  AND p.phone_e164 IS NULL;

CREATE INDEX IF NOT EXISTS idx_patients_phone_e164
    ON public.patients (phone_e164)
    WHERE phone_e164 IS NOT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS idx_patients_auth_user_id_unique
    ON public.patients (auth_user_id)
    WHERE auth_user_id IS NOT NULL;

-- Refresh PostgREST's cached view of the table so the API can see the new fields.
NOTIFY pgrst, 'reload schema';
