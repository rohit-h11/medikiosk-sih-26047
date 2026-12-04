import React, { useEffect, useRef, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { ArrowLeft, ArrowRight, FileText, MessageSquare, Search } from 'lucide-react';
import { AbdmLogo } from '@/assets/AbdmLogo';
import { LoadingIndicator } from '@/components/LoadingIndicator';
import '@/styles/screen_d4_records.css';

interface Props {
  onBack?: () => void;
  onProceedConsultation?: () => void;
  onAuthExpired?: () => void;
}

type Sort = 'newest' | 'oldest' | 'relevance';
type Kind = 'tests' | 'prescriptions' | 'other';

interface Filters {
  start?: string | null;
  end?: string | null;
  kind?: Kind | null;
  condition?: string;
  facility?: string;
  test?: string;
  medicine?: string;
}

interface RecordEntry {
  id: string;
  document_type: string;
  kind: Kind;
  title: string;
  record_date: string | null;
  facility: string | null;
  ocr_status: string;
  snippet?: string | null;
}

interface RecordDetail extends RecordEntry {
  tests: { test_name: string; observed_value?: string; unit?: string; reference_range?: string }[];
  medications: { name: string; dosage?: string; frequency?: string; duration?: string }[];
  diagnoses: { condition: string }[];
  file_url: string | null;
  file_type: 'pdf' | 'image' | null;
  original: boolean;
  sample_text: string | null;
  clinical_summary?: string | null;
}

interface Page {
  items: RecordEntry[];
  next_offset: number | null;
  years: number[];
  filters: Filters;
  term: string;
  sort: Sort;
  notices: string[];
}

interface Query {
  query: string;
  applied?: Filters;
  sort?: Sort;
}

const API = '/api/v1/patient/history';
const kinds: Record<Kind, string> = { tests: 'Tests', prescriptions: 'Prescriptions', other: 'Other records' };
const badges: Record<Kind, string> = { tests: 'Test report', prescriptions: 'Prescription', other: 'Medical document' };
const facets = [
  ['condition', 'Condition'],
  ['facility', 'Hospital or clinic'],
  ['test', 'Test name'],
  ['medicine', 'Medicine'],
] as const;

class RequestError extends Error {
  constructor(readonly status: number, message: string) { super(message); }
}

async function request<T>(path: string, options: RequestInit = {}): Promise<T> {
  const response = await fetch(API + path, { cache: 'no-store', ...options });
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    throw new RequestError(response.status, typeof data.detail === 'string' ? data.detail : 'Please try again.');
  }
  return response.json();
}

function post(body: object) {
  return { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) };
}

function formatDate(day: string | null, options: Intl.DateTimeFormatOptions, unknown = 'Date unknown') {
  if (!day) return unknown;
  return new Intl.DateTimeFormat('en-IN', { timeZone: 'UTC', ...options }).format(new Date(day));
}

function dateFilter(filters: Filters) {
  if (!filters.start && !filters.end) return '';
  const year = filters.start?.slice(0, 4);
  if (year && filters.start === year + '-01-01' && filters.end === year + '-12-31') return year;
  return [filters.start && 'From ' + filters.start, filters.end && 'Through ' + filters.end].filter(Boolean).join(' · ');
}

export const ScreenD4_Records: React.FC<Props> = ({ onBack, onProceedConsultation, onAuthExpired }) => {
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const initialDocument = searchParams.get('document');
  const sourcePage = searchParams.get('page');
  const [input, setInput] = useState('');
  const [query, setQuery] = useState<Query>({ query: '' });
  const [offset, setOffset] = useState(0);
  const [page, setPage] = useState<Page | null>(null);
  const [loading, setLoading] = useState(true);
  const [searchRequestPending, setSearchRequestPending] = useState(false);
  const [error, setError] = useState('');
  const [filtersOpen, setFiltersOpen] = useState(false);
  const [draft, setDraft] = useState<Filters>({});
  const [detailId, setDetailId] = useState<string | null>(initialDocument);
  const [detail, setDetail] = useState<RecordDetail | null>(null);
  const [detailError, setDetailError] = useState('');
  const [showScan, setShowScan] = useState(false);
  const [scanFailed, setScanFailed] = useState(false);
  const [scanLoading, setScanLoading] = useState(false);
  const list = useRef<HTMLDivElement>(null);
  const modal = useRef<HTMLDialogElement>(null);
  const fetching = useRef(false);
  const browsePosition = useRef<number | null>(null);
  const browseState = useRef<{ query: Query; page: Page | null; offset: number } | null>(null);
  const restored = useRef(false);

  useEffect(() => {
    if (restored.current) {
      restored.current = false;
      return;
    }
    const controller = new AbortController();
    const { signal } = controller;
    fetching.current = true;
    setLoading(true);
    setError('');
    request<Page>('/search', { ...post({ ...query, offset }), signal })
      .then(result => setPage(previous => ({
        ...result,
        years: offset ? (previous?.years ?? []) : result.years,
        items: offset ? [...(previous?.items ?? []), ...result.items.filter(
          item => !previous?.items.some(existing => existing.id === item.id)
        )] : result.items,
      })))
      .catch((err: Error) => {
        if (signal.aborted) return;
        if (err instanceof RequestError && err.status === 401) {
          onAuthExpired?.();
        } else {
          setError(err.message);
        }
      })
      .finally(() => {
        if (!signal.aborted) {
          fetching.current = false;
          setLoading(false);
          setSearchRequestPending(false);
        }
      });
    return () => controller.abort();
  }, [query, offset, onAuthExpired]);

  useEffect(() => {
    if (loading || browsePosition.current === null || query.query) return;
    if (list.current) list.current.scrollTop = browsePosition.current;
    browsePosition.current = null;
  }, [loading, page, query]);

  useEffect(() => {
    if (!detailId) return;
    const controller = new AbortController();
    setDetail(null);
    setDetailError('');
    request<RecordDetail>('/documents/' + encodeURIComponent(detailId), { signal: controller.signal })
      .then(document => {
        setDetail(document);
        if (detailId === initialDocument && document.file_url) {
          setShowScan(true);
          setScanLoading(true);
        }
      })
      .catch(err => {
        if (controller.signal.aborted) return;
        if (err instanceof RequestError && err.status === 401) onAuthExpired?.();
        else setDetailError(err.message);
      });
    return () => controller.abort();
  }, [detailId, initialDocument, onAuthExpired]);

  useEffect(() => {
    const dialog = modal.current;
    if (detailId) {
      if (dialog && !dialog.open) dialog.showModal();
    } else if (dialog?.open) {
      dialog.close();
    }
  }, [detailId]);

  function refresh(next: Query) {
    fetching.current = true;
    setOffset(0);
    setQuery(next);
    setLoading(true);
    if (list.current) list.current.scrollTop = 0;
  }

  function search(event: React.FormEvent) {
    event.preventDefault();
    if (!input.trim()) {
      clear();
      return;
    }
    setSearchRequestPending(true);
    if (!query.query) {
      browseState.current = { query, page, offset };
      browsePosition.current = list.current?.scrollTop ?? 0;
    }
    refresh({ query: input.trim() });
  }

  function clear() {
    setInput('');
    setSearchRequestPending(false);
    const snapshot = browseState.current;
    browseState.current = null;
    if (!snapshot?.page || query === snapshot.query) {
      refresh({ query: '' });
      return;
    }
    restored.current = true;
    fetching.current = false;
    setLoading(false);
    setError('');
    setQuery(snapshot.query);
    setPage(snapshot.page);
    setOffset(snapshot.offset);
  }

  function loadMore() {
    if (fetching.current || page?.next_offset == null || error) return;
    fetching.current = true;
    setOffset(page.next_offset);
  }

  function setFilters(filters: Filters) {
    refresh({ query: page?.term ?? '', applied: filters, sort: page?.sort });
  }

  function closeModal() {
    setDetailId(null);
    if (initialDocument) setSearchParams({}, { replace: true });
    setDetail(null);
    setShowScan(false);
    setScanFailed(false);
    setScanLoading(false);
  }

  const applied = page?.filters ?? {};
  const searching = !!page?.term;
  const dates = dateFilter(applied);
  const dateYear = dates.match(/^\d{4}$/)?.[0] ?? '';
  const hasFilters = !!(dates || applied.kind || facets.some(([key]) => applied[key]));
  const controls = (
    <button type="button" className="records-control" aria-expanded={filtersOpen}
      onClick={() => { setDraft(applied); setFiltersOpen(!filtersOpen); }}>
      Filters
    </button>
  );

  return (
    <div className="figma-screen-records history-screen">
      <header className="figma-records-header">
        <div className="history-brand">
          <button type="button" className="figma-records-back-btn" onClick={onBack} aria-label="Back">
            <ArrowLeft size={24} strokeWidth={2.5} />
          </button>
          <div className="figma-records-brand-logo">
            <span className="figma-records-brand-medi">Medi</span><span className="figma-records-brand-kiosk">Kiosk</span>
          </div>
        </div>
        <AbdmLogo size={64} />
      </header>

      <main className="history-content">
        <h1 className="figma-records-patient-name history-title">My medical history</h1>
        <form className="history-search" onSubmit={search}>
          <label className="history-search-box">
            <Search size={21} aria-hidden="true" />
            <input aria-label="Search your medical history" placeholder="Search your medical history"
              maxLength={250} value={input} onChange={event => setInput(event.target.value)} />
          </label>
          <button type="submit" className="history-link history-search-submit" disabled={searchRequestPending} aria-busy={searchRequestPending}>
            {searchRequestPending ? <LoadingIndicator label="Searching…" size="small" variant="spinner" /> : 'Search'}
          </button>
        </form>
        {(hasFilters || searching || input && page) ? (
          <div className="history-chips" aria-label="Applied search filters">
            {dates && <button type="button" className="figma-record-type-badge" onClick={() => setFilters({ ...applied, start: null, end: null })}> {dates} × </button>}
            {applied.kind && <button type="button" className="figma-record-type-badge" onClick={() => setFilters({ ...applied, kind: null })}>{kinds[applied.kind]} ×</button>}
            {facets.map(([key, label]) => applied[key] && (
              <button type="button" key={key} className="figma-record-type-badge"
                onClick={() => setFilters({ ...applied, [key]: '' })}>{label}: {applied[key]} ×</button>
            ))}
            {page?.term && <button type="button" className="figma-record-type-badge"
              onClick={() => { setInput(''); refresh({ query: '', applied, sort: 'newest' }); }}>Related to {page.term} ×</button>}
            <button type="button" className="history-link" onClick={clear}>Clear search</button>
          </div>
        ) : <p className="figma-record-notes history-hint">Try “thyroid tests from 2024”</p>}

        <div className="history-toolbar">
          <h2>{searching || hasFilters ? 'Search results' : 'Timeline'}</h2>
          <div className="history-controls">
            {!!page?.years.length && <select className="records-control" aria-label="Jump to year" value={dateYear}
              onChange={event => {
                const year = event.target.value;
                setFilters({ ...applied, start: year ? year + '-01-01' : null, end: year ? year + '-12-31' : null });
              }}>
              <option value="">Jump to year</option>
              {page.years.map(year => <option key={year} value={year}>{year}</option>)}
            </select>}
            <select className="records-control" aria-label="Sort records" value={page?.sort ?? 'newest'}
              onChange={event => refresh({ query: page?.term ?? '', applied, sort: event.target.value as Sort })}>
              <option value="newest">Newest first</option>
              <option value="oldest">Oldest first</option>
              {searching && <option value="relevance">Best match</option>}
            </select>
            {controls}
          </div>
        </div>

        {page?.notices.map(note => <p key={note} className="figma-record-notes" role="status">{note}</p>)}
        <div className="figma-records-mainbox history-frame">
          <div className="history-list" ref={list} tabIndex={0} aria-label="Medical records" aria-busy={loading}
            onScroll={event => {
              const panel = event.currentTarget;
              if (panel.scrollHeight - panel.scrollTop - panel.clientHeight < 120) loadMore();
            }}>
            {error && <p role="alert">{error} <button type="button" className="history-link"
              onClick={() => setQuery({ ...query })}>Try again</button></p>}
            {loading && !page ? (
              <div className="history-skeleton-list" role="status" aria-label="Loading medical records">
                {Array.from({ length: 5 }, (_, index) => (
                  <div className="history-skeleton-entry" key={index} aria-hidden="true">
                    <span className="history-skeleton-bar history-skeleton-date" />
                    <span className="history-skeleton-dot" />
                    <span className="history-skeleton-body">
                      <span className="history-skeleton-bar history-skeleton-title" />
                      <span className="history-skeleton-bar history-skeleton-badge" />
                      <span className="history-skeleton-bar history-skeleton-copy" />
                    </span>
                  </div>
                ))}
              </div>
            ) : (
              <>
                {loading && offset === 0 && (
                  <div className="history-inline-loading">
                    <LoadingIndicator
                      label={searchRequestPending ? 'Searching medical history…' : 'Updating timeline…'}
                      size="small"
                      variant="spinner"
                    />
                  </div>
                )}
                {!loading && !error && page?.items.length === 0 && <p role="status">
                  {hasFilters || searching ? 'No records match. Try removing a filter or changing your search.' : 'There are no medical records in your history yet.'}
                </p>}
                {page?.items.map((record, index) => {
                  const previous = page.items[index - 1];
                  const group = record.record_date?.slice(0, 7);
                  const groupStart = !previous || previous.record_date?.slice(0, 7) !== group;
                  return (
                    <React.Fragment key={record.id}>
                      {page.sort !== 'relevance' && groupStart && <h3 className="history-month">
                        {formatDate(record.record_date, { month: 'long', year: 'numeric' })}
                      </h3>}
                      <button type="button" className="figma-record-entry history-entry"
                        onClick={() => {
                          if (record.document_type === 'clinical_interview') {
                            navigate(`/consultation/review/${record.id}`);
                          } else {
                            setDetailError('');
                            setDetailId(record.id);
                          }
                        }}>
                        <span className="figma-record-date history-date">
                          {formatDate(record.record_date, page.sort === 'relevance'
                            ? { day: 'numeric', month: 'short', year: 'numeric' }
                            : { day: 'numeric', month: 'short' }, '—')}
                        </span>
                        <span className="history-dot" aria-hidden="true" />
                        <span className="history-entry-body">
                          <span className="figma-record-title">{record.title}</span>
                          <span className="figma-record-type-badge">
                            {record.document_type === 'clinical_interview' ? 'Consultation summary' : badges[record.kind]}
                          </span>
                          {record.facility && <span className="figma-record-notes">{record.facility}</span>}
                          {record.document_type !== 'clinical_interview' && record.snippet && <span className="figma-record-notes">{record.snippet}</span>}
                          {record.ocr_status !== 'completed' && <span className="figma-record-notes">Extracted details unavailable</span>}
                        </span>
                      </button>
                    </React.Fragment>
                  );
                })}
                {loading && offset > 0 && (
                  <div className="history-load-more-loading">
                    <LoadingIndicator label="Loading more records…" size="small" variant="spinner" />
                  </div>
                )}
                {!loading && !error && page?.next_offset != null && (
                  <button type="button" className="history-link" onClick={loadMore}>Load more records</button>
                )}
              </>
            )}
          </div>

          {filtersOpen && <form className="history-filters" aria-label="Filters"
            onSubmit={event => { event.preventDefault(); setFilters(draft); setFiltersOpen(false); }}>
            <div className="history-filter-heading"><h3>Filters</h3>
              <button type="button" className="history-link" onClick={() => setFiltersOpen(false)} aria-label="Close filters">×</button>
            </div>
            {!!page?.years.length && <label>Year
              <select className="records-control" value={dateFilter(draft).match(/^\d{4}$/)?.[0] ?? ''}
                onChange={event => {
                  const year = event.target.value;
                  setDraft({ ...draft, start: year ? year + '-01-01' : null, end: year ? year + '-12-31' : null });
                }}>
                <option value="">Any year</option>
                {page.years.map(year => <option key={year} value={year}>{year}</option>)}
              </select>
            </label>}
            <label>Record type
              <select className="records-control" value={draft.kind ?? ''}
                onChange={event => setDraft({ ...draft, kind: (event.target.value || null) as Kind | null })}>
                <option value="">Any type</option>
                {Object.entries(kinds).map(([kind, label]) => <option key={kind} value={kind}>{label}</option>)}
              </select>
            </label>
            <label>Condition
              <input className="records-control" value={draft.condition ?? ''} maxLength={100}
                onChange={event => setDraft({ ...draft, condition: event.target.value })} placeholder="e.g. Diabetes" />
            </label>
            <details>
              <summary className="records-control">More filters</summary>
              {facets.slice(1).map(([key, label]) => <label key={key}>{label}
                <input className="records-control" value={draft[key] ?? ''} maxLength={100}
                  onChange={event => setDraft({ ...draft, [key]: event.target.value })} />
              </label>)}
              <label>From date<input className="records-control" type="date" value={draft.start ?? ''}
                max={draft.end || undefined} onChange={event => setDraft({ ...draft, start: event.target.value || null })} /></label>
              <label>Through date<input className="records-control" type="date" value={draft.end ?? ''}
                min={draft.start || undefined} onChange={event => setDraft({ ...draft, end: event.target.value || null })} /></label>
            </details>
            <div className="history-filter-actions">
              <button type="button" className="history-link" onClick={() => setDraft({})}>Reset</button>
              <button type="submit" className="history-link">Apply filters</button>
            </div>
          </form>}
        </div>
      </main>

      <button type="button" className="figma-records-proceed-btn" onClick={onProceedConsultation}>
        Continue to consultation <ArrowRight size={22} strokeWidth={2.5} />
      </button>
      <button type="button" className="figma-records-floating-btn" onClick={onProceedConsultation}
        aria-label="Start consultation"><MessageSquare size={32} /></button>

      <dialog className="history-dialog" ref={modal} aria-labelledby="history-dialog-title"
        onCancel={event => { event.preventDefault(); closeModal(); }}>
        <div className="history-filter-heading">
          <h2 id="history-dialog-title">{detail?.title ?? 'Medical record'}</h2>
          <button type="button" className="history-link" aria-label="Close" onClick={closeModal}>×</button>
        </div>
        {detailId && (detailError ? <p role="alert">{detailError}</p> : !detail ? (
          <div className="history-detail-skeleton" role="status" aria-label="Loading record details">
            <LoadingIndicator label="Loading record…" size="small" variant="spinner" />
            <span className="history-skeleton-bar history-skeleton-copy" />
            <span className="history-skeleton-bar history-skeleton-title" />
            <span className="history-skeleton-bar history-skeleton-copy" />
            <span className="history-skeleton-bar history-skeleton-copy history-skeleton-copy--short" />
          </div>
        ) : (
          <div className="history-detail">
            <p>{formatDate(detail.record_date, { day: 'numeric', month: 'short', year: 'numeric' })}{detail.facility && ' · ' + detail.facility}</p>
            <p className="figma-record-notes">
              {detail.clinical_summary ? 'Saved after your consultation' : 'Extracted from the document'}
            </p>
            {detail.clinical_summary && <section><h3>Consultation summary</h3><p>{detail.clinical_summary}</p></section>}
            {detail.tests.length > 0 && <section><h3>Tests</h3><dl>
              {detail.tests.map((test, index) => <React.Fragment key={index}>
                <dt>{test.test_name}</dt><dd>{[test.observed_value, test.unit].filter(Boolean).join(' ') || '—'}
                  {test.reference_range && <span> · Report range: {test.reference_range}</span>}</dd>
              </React.Fragment>)}
            </dl></section>}
            {detail.medications.length > 0 && <section><h3>Prescribed medicines</h3><dl>
              {detail.medications.map((medicine, index) => <React.Fragment key={index}>
                <dt>{medicine.name}</dt><dd>{[medicine.dosage, medicine.frequency, medicine.duration].filter(Boolean).join(' · ') || '—'}</dd>
              </React.Fragment>)}
            </dl></section>}
            {detail.diagnoses.length > 0 && <section><h3>Documented conditions</h3>
              <ul>{detail.diagnoses.map((diagnosis, index) => <li key={index}>{diagnosis.condition}</li>)}</ul>
            </section>}
            {detail.sample_text && <details><summary>View sample document text</summary><p>{detail.sample_text}</p></details>}
            {detail.file_url ? <>
              <button type="button" className="history-link history-file-action" aria-expanded={showScan}
                onClick={() => {
                  const next = !showScan;
                  setShowScan(next);
                  setScanLoading(next && !!detail.file_url);
                  setScanFailed(false);
                }}>
                <FileText size={18} />{showScan ? 'Hide document' : detail.original ? 'View original document' : 'View scanned copy'}
              </button>
              {showScan && (scanFailed ? <p role="alert">The scan could not be opened. Close and reopen this record to try again.</p> : (
                <div className="history-scan-frame" aria-busy={scanLoading}>
                  {scanLoading && <div className="history-scan-loading"><LoadingIndicator label="Opening document…" size="small" variant="spinner" /></div>}
                  {detail.file_type === 'pdf'
                    ? <iframe className="history-scan history-pdf" src={detail.file_url + (sourcePage && /^\d+$/.test(sourcePage) ? `#page=${sourcePage}` : '')} title={detail.title + ' PDF'}
                      referrerPolicy="no-referrer" onLoad={() => setScanLoading(false)} onError={() => { setScanLoading(false); setScanFailed(true); }} />
                    : <img className="history-scan" src={detail.file_url} alt={detail.title + ' scan'} referrerPolicy="no-referrer"
                      onLoad={() => setScanLoading(false)} onError={() => { setScanLoading(false); setScanFailed(true); }} />}
                </div>
              ))}
            </> : !detail.sample_text && !detail.clinical_summary && <p className="figma-record-notes">The document file is unavailable.</p>}
          </div>
        ))}
      </dialog>
    </div>
  );
};

export default ScreenD4_Records;
