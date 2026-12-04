import React, { useEffect, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import { ArrowLeft, CheckCircle2, FileText } from 'lucide-react';
import { AbdmLogo } from '@/assets/AbdmLogo';
import { LoadingIndicator } from '@/components/LoadingIndicator';
import { useTranslation } from '@/hooks/useTranslation';
import '@/styles/screen_d4_records.css';
import '@/styles/screen_d_chatbot.css';
import '@/styles/visit_review.css';

interface RecordSource {
  text: string;
  document_id: string | null;
  page: number | null;
}

interface View {
  labels: Record<string, string>;
  reason: string | null;
  concerns: string[];
  statements: { text: string; question: string | null }[];
  story: string[];
  past_records: {
    date: string | null;
    topic?: string | null;
    findings: (RecordSource & { prior_visit_id?: string | null })[];
    replies: { question: string | null; answer: string; test_result?: (RecordSource & { date: string | null }) | null }[];
  }[];
  symptom_details: { label: string; value: string | null }[];
  missing: string[];
  unresolved: string[];
  urgent: string | null;
}

interface SavedVisit {
  date: string;
  language: string;
  view?: View;
  legacy?: string;
}

export const VisitReview: React.FC<{ onAuthExpired: () => void }> = ({ onAuthExpired }) => {
  const { reviewId } = useParams();
  const navigate = useNavigate();
  const { t } = useTranslation();
  const [visit, setVisit] = useState<SavedVisit | null>(null);
  const [status, setStatus] = useState<'loading' | 'saving' | 'ready' | 'unavailable' | 'pending'>('loading');
  const [attempt, setAttempt] = useState(0);
  const endpoint = `/api/v1/patient/history/visits/${encodeURIComponent(reviewId || '')}`;

  useEffect(() => {
    const controller = new AbortController();
    setStatus('loading');
    setVisit(null);
    fetch(endpoint, { cache: 'no-store', signal: controller.signal })
      .then(async response => {
        if (controller.signal.aborted) return;
        if (response.status === 401) return onAuthExpired();
        if (response.status === 409) return setStatus('pending');
        if (!response.ok) throw new Error('Visit unavailable');
        const saved = await response.json();
        if (!controller.signal.aborted) {
          setVisit(saved);
          setStatus('ready');
        }
      })
      .catch(() => { if (!controller.signal.aborted) setStatus('unavailable'); });
    return () => controller.abort();
  }, [endpoint, attempt, onAuthExpired]);

  async function retrySave() {
    setStatus('saving');
    try {
      const response = await fetch(`${endpoint}/save`, { method: 'POST' });
      if (response.status === 401) return onAuthExpired();
      if (!response.ok) throw new Error('Save failed');
      setAttempt(value => value + 1);
    } catch {
      setStatus('pending');
    }
  }

  const view = visit?.view;
  const labels = view?.labels;
  const sources = view?.past_records.flatMap(record => [
    ...record.findings.map(finding => ({ ...finding, date: record.date })),
    ...record.replies.flatMap(reply => reply.test_result ? [reply.test_result] : []),
  ]) || [];
  const formatDate = (date: string | null) => date
    ? new Intl.DateTimeFormat(visit?.language || 'en', {
        day: 'numeric', month: 'long', year: 'numeric', timeZone: 'UTC',
      }).format(new Date(date))
    : labels?.undated;

  return (
    <div className="figma-screen-records visit-review" lang={visit?.language}>
      <header className="figma-records-header">
        <button className="figma-records-back-btn" aria-label={t('back_to_profile')} onClick={() => navigate('/profile')}>
          <ArrowLeft size={22} />
        </button>
        <div className="figma-records-brand-logo" aria-label="MediKiosk">
          <span className="figma-records-brand-medi">Medi</span><span className="figma-records-brand-kiosk">Kiosk</span>
        </div>
        <div className="figma-records-abdm-wrapper"><AbdmLogo size={90} /></div>
      </header>
      <main className="visit-review-main" aria-busy={status === 'loading' || status === 'saving'}>
        <div className="visit-review-heading">
          <h1>{labels?.title || t('visit_title')}</h1>
          {visit?.date && <time dateTime={visit.date}>{formatDate(visit.date)}</time>}
        </div>
        {(status === 'loading' || status === 'saving') && (
          <LoadingIndicator size="small" label={t(status === 'saving' ? 'visit_saving' : 'visit_loading')} />
        )}
        {status === 'pending' && <section className="visit-review-card">
          <p role="alert">{t('visit_save_failed')}</p>
          <button className="figma-chatbot-btn-finish" onClick={retrySave}>{t('visit_retry_save')}</button>
        </section>}
        {status === 'unavailable' && <section className="visit-review-card">
          <p role="alert">{t('visit_unavailable')}</p>
          <button className="history-link" onClick={() => setAttempt(value => value + 1)}>{t('visit_retry')}</button>
        </section>}
        {visit?.legacy && <section className="visit-review-card"><p className="visit-review-legacy">{visit.legacy}</p></section>}
        {view && labels && <>
          {view.urgent && <section className="figma-chatbot-redflag-alert" role="alert">
            <div><h2>{labels.urgent}</h2><p>{view.urgent}</p></div>
          </section>}
          <section className="visit-review-card">
            <h2>{labels.today}</h2>
            {view.reason && <p className="visit-review-reason">{view.reason}</p>}
            {!!view.story?.length && <p>{view.story.join(' · ')}</p>}
            {!!view.concerns.length && <div><strong>{labels.concern}</strong>
              {view.concerns.map((concern, index) => <p key={index}>{concern}</p>)}
            </div>}
            {view.statements.map((statement, index) => <div key={index}>
              {statement.question && <p className="figma-record-notes">{labels.asked} · {statement.question}</p>}
              <p>{statement.text}</p>
            </div>)}
          </section>
          <section className="visit-review-card">
            <h2>{labels.history}</h2>
            {!view.past_records.length && <p>{labels.empty_history}</p>}
            {view.past_records.map((record, index) => <article className="visit-review-record" key={index}>
              <h3>{[record.topic, formatDate(record.date)].filter(Boolean).join(' · ')}</h3>
              {record.findings.map((finding, index) => <p key={index}>
                {finding.prior_visit_id && <strong>{labels.prior_statement} · </strong>}{finding.text}
              </p>)}
              {record.replies.map((reply, index) => <div className="visit-review-reply" key={index}>
                {reply.question && <p className="figma-record-notes">{labels.asked} · {reply.question}</p>}
                <p><strong>{labels.you_said}</strong> · {reply.answer}</p>
                {reply.test_result && <p>
                  <strong>{labels.test_result}</strong> · {formatDate(reply.test_result.date)} · {reply.test_result.text}
                </p>}
              </div>)}
            </article>)}
          </section>
          <section className="visit-review-card">
            <h2>{labels.unclear}</h2>
            {view.unresolved.length ? <ul>
              {view.unresolved.map((gap, index) => <li key={index}>{gap}</li>)}
            </ul> : <p>{view.missing.length ? labels.see_symptom_details || labels.missing_fields : labels.empty_unclear}</p>}
          </section>
          <details className="visit-review-card" open>
            <summary>{labels.details}</summary>
            {labels.symptom_details && <h3>{labels.symptom_details}</h3>}
            <dl className="visit-review-symptoms">
              {view.symptom_details.map((symptom, index) => <div key={index}>
                <dt>{symptom.label}</dt>
                <dd className={symptom.value === null ? 'visit-review-unestablished' : undefined}>
                  {symptom.value ?? (labels.not_established || labels.missing_fields)}
                </dd>
              </div>)}
            </dl>
            {[...new Map(view.past_records.flatMap(record => record.findings.flatMap(finding =>
              finding.prior_visit_id ? [[finding.prior_visit_id, record.date] as const] : []
            ))).entries()].map(([id, date]) => (
              <Link key={id} className="history-link visit-review-source" to={`/consultation/review/${id}`}>
                <FileText size={16} />{labels.prior_visit} · {formatDate(date)}
              </Link>
            ))}
            {[...new Map(sources
              .filter(finding => finding.document_id)
              .map(finding => {
                const query = new URLSearchParams({ document: finding.document_id! });
                if (finding.page) query.set('page', String(finding.page));
                return [query.toString(), finding] as const;
              })).entries()].map(([query, finding]) => (
              <Link key={query} className="history-link visit-review-source" to={`/records?${query}`}>
                <FileText size={16} />{labels.source} · {formatDate(finding.date)}
                {finding.page ? ` · ${labels.page} ${finding.page}` : ''}
              </Link>
            ))}
          </details>
        </>}
        <footer className="visit-review-footer">
          {labels && <p className="visit-review-saved"><CheckCircle2 size={18} />{labels.saved}</p>}
          <div>
            <Link className="history-link" to="/records">{labels?.records || t('my_records')}</Link>
            <button className="figma-chatbot-btn-finish" onClick={() => navigate('/profile')}>
              {labels?.finish || t('back_to_profile')}
            </button>
          </div>
        </footer>
      </main>
    </div>
  );
};
