import React, { useState, useEffect, useCallback } from 'react';
import { BrowserRouter, Routes, Route, useNavigate, Navigate, useLocation } from 'react-router-dom';
import { VoiceProvider, useVoiceContext } from './context/VoiceContext';
import { ScreenD_Auth } from './pages/ScreenD_Auth';
import { ScreenD4_PatientProfile } from './pages/ScreenD4_PatientProfile';
import { ScreenD4_UploadDocument } from './pages/ScreenD4_UploadDocument';
import { ScreenD4_Records } from './pages/ScreenD4_Records';
import { ScreenD_Chatbot } from './pages/ScreenD_Chatbot';
import { VisitReview } from './pages/VisitReview';
import { MobileUploadPage } from './pages/MobileUploadPage';
import { LoadingIndicator } from './components/LoadingIndicator';
import { AbhaProfile } from './types/abha';

const SessionRestoring: React.FC<{ onRetry?: () => void }> = ({ onRetry }) => (
  <main className="mk-session-loading" aria-busy={!onRetry}>
    <div className="mk-session-loading__brand">Medi<span>Kiosk</span></div>
    {onRetry ? (
      <>
        <p role="alert">Your patient session could not be restored.</p>
        <button type="button" className="figma-chatbot-btn-finish" onClick={onRetry}>Try again</button>
      </>
    ) : <LoadingIndicator label="Restoring your patient session…" size="large" />}
  </main>
);

const AppRoutes: React.FC = () => {
  const navigate = useNavigate();
  const location = useLocation();
  const { setLanguage } = useVoiceContext();

  const [activePatient, setActivePatient] = useState<AbhaProfile | null>(null);
  const [activeDocument, setActiveDocument] = useState<any>(null);
  const [sessionReady, setSessionReady] = useState(false);
  const [sessionRestoreFailed, setSessionRestoreFailed] = useState(false);
  const [sessionRestoreAttempt, setSessionRestoreAttempt] = useState(0);

  // Rehydrate active patient from Kiosk Database on mount / page refresh
  useEffect(() => {
    const controller = new AbortController();
    const fetchSession = async () => {
      try {
        const res = await fetch('/api/v1/kiosk/session', { signal: controller.signal });
        if (res.status === 401) return;
        if (!res.ok) throw new Error('Patient session request failed');
        const data = await res.json();
        if (controller.signal.aborted) return;
        if (typeof data.authenticated !== 'boolean' || (data.authenticated && !data.patient?.id)) {
          throw new Error('Incomplete patient session');
        }
        if (data.authenticated && data.patient) {
          if (data.language) setLanguage(data.language);
          setActivePatient({
            patientId: typeof data.patient.id === 'string' ? data.patient.id : undefined,
            abhaNumber: data.patient.abha_number || '',
            abhaAddress: data.patient.abha_address || undefined,
            name: data.patient.name,
            gender: data.patient.gender,
            age: data.patient.age,
            mobile: data.patient.phone,
            photoUrl: data.patient.photo_url,
            prakriti: data.patient.prakriti,
            recordsCount: 8,
            documentsCount: 0,
          });
        }
      } catch {
        if (!controller.signal.aborted) setSessionRestoreFailed(true);
      } finally {
        if (!controller.signal.aborted) setSessionReady(true);
      }
    };
    fetchSession();
    return () => controller.abort();
  }, [sessionRestoreAttempt, setLanguage]);

  const retrySessionRestore = () => {
    setSessionReady(false);
    setSessionRestoreFailed(false);
    setSessionRestoreAttempt(attempt => attempt + 1);
  };

  // Called after patient phone/password authentication succeeds.
  const handleLoginSuccess = (profile: AbhaProfile) => {
    setActivePatient(profile);
    navigate('/profile');
  };

  const handleLogout = async () => {
    try {
      await fetch('/api/v1/kiosk/session/logout', { method: 'POST' });
    } catch (e) {
      console.warn('Kiosk session logout notice:', e);
    }
    setActivePatient(null);
    setActiveDocument(null);
    navigate('/');
  };

  const handleAuthExpired = useCallback(() => {
    setActivePatient(null);
    setActiveDocument(null);
    navigate('/', { replace: true });
  }, [navigate]);

  const [consultationError, setConsultationError] = useState(false);
  const openConsultation = async () => {
    setConsultationError(false);
    try {
      const response = await fetch('/api/v1/kiosk/session/consultation', { method: 'POST' });
      if (response.status === 401) return handleAuthExpired();
      if (!response.ok) throw new Error('Consultation unavailable');
      navigate('/consultation');
    } catch {
      setConsultationError(true);
    }
  };

  const requirePatient = (element: React.ReactNode) => {
    if (sessionRestoreFailed) return <SessionRestoring onRetry={retrySessionRestore} />;
    if (!sessionReady) return <SessionRestoring />;
    if (!activePatient) return <Navigate to="/" replace state={{ from: location.pathname }} />;
    return element;
  };


  return (
    <>
    {consultationError && <div role="alert">The consultation could not be opened. Please try again.</div>}
    <Routes>
      {/* 1. Patient phone/password sign-in and account creation */}
      <Route
        path="/"
        element={
          sessionRestoreFailed ? <SessionRestoring onRetry={retrySessionRestore} />
            : !sessionReady ? <SessionRestoring />
            : activePatient ? <Navigate to="/profile" replace />
              : <ScreenD_Auth onBack={() => navigate('/')} onLoginSuccess={handleLoginSuccess} />
        }
      />
      <Route path="/login" element={<Navigate to="/" replace />} />

      {/* 2. Screen D4: 1:1 Verified Patient Profile & Records Dashboard */}
      <Route
        path="/profile"
        element={requirePatient(
          <ScreenD4_PatientProfile
            profile={activePatient}
            onBack={() => navigate('/')}
            onLogout={handleLogout}
            onStartConsultation={openConsultation}
            onUploadDocument={() => navigate('/upload-document')}
            onViewRecords={() => navigate('/records')}
          />
        )}
      />
      <Route path="/d4" element={<Navigate to="/profile" replace />} />

      {/* 3. Screen D4 i: 1:1 Figma Document Upload Screen (Scan Camera / Upload from Device) */}
      <Route
        path="/upload-document"
        element={requirePatient(
          <ScreenD4_UploadDocument
            profile={activePatient}
            onBack={() => navigate('/profile')}
            onProceedConsultation={(doc) => {
              if (doc) setActiveDocument(doc);
              void openConsultation();
            }}
          />
        )}
      />
      <Route path="/scan-document" element={<Navigate to="/upload-document" replace />} />
      <Route path="/d4/upload" element={<Navigate to="/upload-document" replace />} />

      {/* 4. Screen D4 ii: 1:1 Figma Patient Summary & Past Reports (Node 273:2914) */}
      <Route
        path="/records"
        element={requirePatient(
          <ScreenD4_Records
            onBack={() => navigate('/profile')}
            onProceedConsultation={openConsultation}
            onAuthExpired={handleAuthExpired}
          />
        )}
      />
      <Route path="/d4/records" element={<Navigate to="/records" replace />} />
      <Route path="/past-records" element={<Navigate to="/records" replace />} />

      {/* 5. Screen 3: Clinical Consultation & Voice Interview (1:1 Figma Dchatbot) */}
      <Route
        path="/consultation"
        element={requirePatient(
          <ScreenD_Chatbot
            profile={activePatient}
            attachedDocument={activeDocument}
            onBack={() => navigate('/profile')}
            onAuthExpired={handleAuthExpired}
          />
        )}
      />
      <Route path="/consultation/review/:reviewId"
        element={requirePatient(<VisitReview onAuthExpired={handleAuthExpired} />)} />
      <Route path="/voice-interview" element={<Navigate to="/consultation" replace />} />

      {/* Mobile Upload Flow */}
      <Route path="/mobile-upload" element={<MobileUploadPage />} />

      {/* Fallback */}
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
    </>
  );
};

export const App: React.FC = () => {
  return (
    <VoiceProvider defaultLanguage="hi">
      <BrowserRouter>
        <AppRoutes />
      </BrowserRouter>
    </VoiceProvider>
  );
};

export default App;
