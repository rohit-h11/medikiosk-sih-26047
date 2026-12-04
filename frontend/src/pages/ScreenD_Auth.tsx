/** Patient phone/password sign-in, retaining the original Screen D voice UI. */

import React, { useEffect, useRef, useState } from 'react';
import { ArrowLeft, Camera, Check, ChevronDown, Eye, EyeOff, Mic, RotateCcw, UserRound, X } from 'lucide-react';
import { AbdmLogo } from '@/assets/AbdmLogo';
import { useTranslation } from '@/hooks/useTranslation';
import { INDIAN_LANGUAGES } from '@/context/VoiceContext';
import { usePushToTalk } from '@/hooks/usePushToTalk';
import { AbhaProfile } from '@/types/abha';
import '@/styles/screen_d_figma.css';

interface ScreenDAuthProps {
  onBack?: () => void;
  onLoginSuccess?: (profile: AbhaProfile) => void;
}

type AuthMode = 'login' | 'register';

function responseMessage(data: any, fallback: string): string {
  const detail = data?.detail;
  if (typeof detail === 'string') return detail;
  if (Array.isArray(detail)) return detail.map((item) => item.msg).filter(Boolean).join(', ') || fallback;
  return fallback;
}

export const ScreenD_Auth: React.FC<ScreenDAuthProps> = ({ onBack, onLoginSuccess }) => {
  const { t, language, setLanguage } = useTranslation();
  const [mode, setMode] = useState<AuthMode>('login');
  const [name, setName] = useState('');
  const [phone, setPhone] = useState('');
  const [password, setPassword] = useState('');
  const [showPassword, setShowPassword] = useState(false);
  const [isDropdownOpen, setIsDropdownOpen] = useState(false);
  const [statusFeedback, setStatusFeedback] = useState<string | null>(null);
  const [isDetecting, setIsDetecting] = useState(false);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [photoBlob, setPhotoBlob] = useState<Blob | null>(null);
  const [photoPreview, setPhotoPreview] = useState<string | null>(null);
  const [cameraOpen, setCameraOpen] = useState(false);
  const videoRef = useRef<HTMLVideoElement>(null);
  const streamRef = useRef<MediaStream | null>(null);

  // Keep the existing Sarvam language detection and push-to-talk interaction unchanged.
  const { isRecording, isProcessing, startRecording, stopRecording } = usePushToTalk({
    onAudioReady: async (result) => {
      if (!result.blob) return;
      setIsDetecting(true);
      setStatusFeedback('⚡ Detecting language with Sarvam AI...');
      try {
        const formData = new FormData();
        formData.append('audio_file', result.blob, 'patient_speech.wav');
        const response = await fetch('/api/v1/interview/detect-language', { method: 'POST', body: formData });
        if (!response.ok) throw new Error(`Detection failed with HTTP ${response.status}`);
        const data = await response.json();
        const detectedCode = data.detected_language;
        const transcript = data.transcript || '';
        if (detectedCode) {
          setLanguage(detectedCode);
          const matchedLang = INDIAN_LANGUAGES.find((item) => item.code === detectedCode);
          const langDisplay = matchedLang ? `${matchedLang.name} (${matchedLang.nativeName})` : detectedCode.toUpperCase();
          setStatusFeedback(`✨ Language detected: ${langDisplay}${transcript ? ` — "${transcript}"` : ''}`);
        } else {
          setStatusFeedback('Speech processed.');
        }
      } catch (error) {
        console.warn('Voice language detection error:', error);
        setStatusFeedback('Speech received.');
      } finally {
        setIsDetecting(false);
      }
    },
  });

  const currentLangObj = INDIAN_LANGUAGES.find((item) => item.code === language) || INDIAN_LANGUAGES[0];

  useEffect(() => () => {
    streamRef.current?.getTracks().forEach((track) => track.stop());
  }, []);

  useEffect(() => () => {
    if (photoPreview) URL.revokeObjectURL(photoPreview);
  }, [photoPreview]);

  useEffect(() => {
    const video = videoRef.current;
    if (cameraOpen && video && streamRef.current) {
      video.srcObject = streamRef.current;
      void video.play().catch(() => undefined);
    }
  }, [cameraOpen]);

  const stopCamera = () => {
    streamRef.current?.getTracks().forEach((track) => track.stop());
    streamRef.current = null;
    setCameraOpen(false);
  };

  const openCamera = async () => {
    if (!navigator.mediaDevices?.getUserMedia) {
      setStatusFeedback('This browser cannot access a camera. Open the app on the laptop in a camera-enabled browser.');
      return;
    }
    try {
      stopCamera();
      const stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: 'user' }, audio: false });
      streamRef.current = stream;
      setCameraOpen(true);
    } catch (error) {
      console.warn('Profile camera could not be opened:', error);
      setStatusFeedback('Camera access was blocked. Allow camera access in your browser, then try again.');
    }
  };

  const capturePhoto = () => {
    const video = videoRef.current;
    if (!video || !video.videoWidth || !video.videoHeight) {
      setStatusFeedback('Wait for the camera preview, then take the photo.');
      return;
    }
    const canvas = document.createElement('canvas');
    canvas.width = video.videoWidth;
    canvas.height = video.videoHeight;
    canvas.getContext('2d')?.drawImage(video, 0, 0, canvas.width, canvas.height);
    canvas.toBlob((blob) => {
      if (!blob) {
        setStatusFeedback('Could not capture the photo. Please try again.');
        return;
      }
      setPhotoBlob(blob);
      setPhotoPreview(URL.createObjectURL(blob));
      stopCamera();
      setStatusFeedback('Profile photo captured.');
    }, 'image/jpeg', 0.9);
  };

  const submitAuth = async () => {
    if (mode === 'register' && name.trim().length < 2) {
      setStatusFeedback('Enter your name to create an account.');
      return;
    }
    if (phone.replace(/\D/g, '').length < 10) {
      setStatusFeedback('Enter a valid 10-digit phone number.');
      return;
    }
    if (!password || (mode === 'register' && password.length < 8)) {
      setStatusFeedback(mode === 'register' ? 'Set a password with at least 8 characters.' : 'Enter your password.');
      return;
    }
    if (mode === 'register' && !photoBlob) {
      setStatusFeedback('Take your profile photo before creating the account.');
      return;
    }

    setIsSubmitting(true);
    setStatusFeedback(mode === 'register' ? 'Creating your account…' : 'Signing in…');
    try {
      let response: Response;
      if (mode === 'register') {
        const formData = new FormData();
        formData.append('name', name.trim());
        formData.append('phone', phone);
        formData.append('password', password);
        formData.append('photo', new File([photoBlob!], 'profile-photo.jpg', { type: 'image/jpeg' }));
        response = await fetch('/api/v1/auth/patient/register', { method: 'POST', body: formData });
      } else {
        response = await fetch('/api/v1/auth/patient/login', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ phone, password }),
        });
      }
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(responseMessage(data, `${mode === 'register' ? 'Account creation' : 'Sign in'} failed (HTTP ${response.status}).`));
      const patient = data.patient || {};
      setStatusFeedback(`${mode === 'register' ? 'Account created' : 'Signed in'}: ${patient.name || 'Patient'}`);
      const profile: AbhaProfile = {
        patientId: typeof patient.id === 'string' ? patient.id : undefined,
        abhaNumber: patient.abha_number || '',
        abhaAddress: patient.abha_address || undefined,
        name: patient.name || name.trim() || 'Patient',
        gender: patient.gender,
        age: patient.age,
        mobile: patient.phone || phone,
        photoUrl: patient.photo_url,
        recordsCount: patient.records_count ?? 0,
        documentsCount: patient.documents_count ?? 0,
        prakriti: patient.prakriti,
      };
      onLoginSuccess?.(profile);
    } catch (error) {
      setStatusFeedback(error instanceof Error ? error.message : 'Could not sign in.');
    } finally {
      setIsSubmitting(false);
    }
  };

  const changeMode = (next: AuthMode) => {
    stopCamera();
    setMode(next);
    setPassword('');
    setShowPassword(false);
    setPhotoBlob(null);
    setPhotoPreview(null);
    setStatusFeedback(null);
  };

  return (
    <div className="figma-screen-d patient-auth-screen">
      <div className="figma-top-bar">
        <button className="figma-back-btn" onClick={onBack || (() => window.history.back())} aria-label="Back">
          <ArrowLeft size={24} strokeWidth={2} />
        </button>
        <div className="figma-header-center">
          <h1 className="figma-welcome-title">{t('welcome_to')}</h1>
          <div className="figma-brand-logo"><span className="figma-brand-medi">Medi</span><span className="figma-brand-kiosk">Kiosk</span></div>
          <p className="figma-subtitle">{t('select_lang_or_mic')}</p>
        </div>
        <AbdmLogo size={70} />
      </div>

      <div className={`figma-main-content patient-auth-main ${mode === 'login' ? 'is-login' : 'is-register'}`}>
        <div className="figma-left-column">
          <label className="figma-lang-label">{t('select_language_label')}</label>
          <div className="figma-dropdown-container">
            <button type="button" className="figma-dropdown-trigger" onClick={() => setIsDropdownOpen(!isDropdownOpen)}>
              <span>{currentLangObj.name} ({currentLangObj.nativeName})</span>
              <ChevronDown size={18} color="#64748b" />
            </button>
            {isDropdownOpen && (
              <div className="figma-dropdown-menu">
                {INDIAN_LANGUAGES.map((item) => (
                  <div key={item.code} className={`figma-dropdown-item ${language === item.code ? 'active' : ''}`} onClick={() => { setLanguage(item.code); setIsDropdownOpen(false); }}>
                    <span>{item.name}</span><span style={{ color: '#64748b' }}>{item.nativeName}</span>
                  </div>
                ))}
              </div>
            )}
          </div>

          <div className="figma-mic-section">
            <button
              type="button"
              className={`figma-mic-circle ${isRecording ? 'recording' : ''} ${isDetecting ? 'detecting' : ''}`}
              onClick={isDetecting || isProcessing ? undefined : isRecording ? stopRecording : startRecording}
              disabled={isDetecting || isProcessing}
              aria-label={isRecording ? 'Stop speaking' : 'Detect voice language'}
            >
              <Mic size={44} color="#000000" strokeWidth={2.2} />
            </button>
            <button type="button" className="figma-btn-tap-to-speak" onClick={isDetecting || isProcessing ? undefined : isRecording ? stopRecording : startRecording} disabled={isDetecting || isProcessing}>
              {isRecording ? t('recording_tap_to_stop') : isDetecting ? 'DETECTING LANGUAGE...' : t('tap_to_speak')}
            </button>
          </div>

          <form className="figma-input-group" onSubmit={(event) => { event.preventDefault(); void submitAuth(); }}>
            {mode === 'register' && (
              <input className="figma-input-field" type="text" autoComplete="name" placeholder="Full name" value={name} onChange={(event) => setName(event.target.value)} />
            )}
            <input
              type="tel"
              inputMode="numeric"
              autoComplete="tel-national"
              className="figma-input-field"
              placeholder={t('patient_phone_placeholder')}
              value={phone}
              onChange={(event) => setPhone(event.target.value)}
            />
            <div className="patient-auth-password-wrap">
              <input
                type={showPassword ? 'text' : 'password'}
                autoComplete={mode === 'register' ? 'new-password' : 'current-password'}
                minLength={mode === 'register' ? 8 : undefined}
                className="figma-input-field"
                placeholder="Password"
                value={password}
                onChange={(event) => setPassword(event.target.value)}
              />
              <button
                type="button"
                className="patient-auth-password-toggle"
                onClick={() => setShowPassword((visible) => !visible)}
                aria-label={showPassword ? 'Hide password' : 'Show password'}
                title={showPassword ? 'Hide password' : 'Show password'}
              >
                {showPassword ? <EyeOff size={19} /> : <Eye size={19} />}
              </button>
            </div>
            <button type="submit" className="patient-auth-submit" disabled={isSubmitting}>
              {isSubmitting ? 'Please wait…' : mode === 'register' ? 'Create account' : 'Sign in'}
            </button>
            <button type="button" className="patient-auth-mode-toggle" onClick={() => changeMode(mode === 'login' ? 'register' : 'login')}>
              {mode === 'login' ? 'New here? Create an account' : 'Already have an account? Sign in'}
            </button>
            {statusFeedback && <span role="status" className="patient-auth-status">{statusFeedback}</span>}
          </form>
        </div>

        {mode === 'register' && (
          <section className="patient-auth-photo" aria-label="Profile photo">
            <h2>Profile photo</h2>
            <p>Take a photo with this laptop’s camera.</p>
            <div className="patient-auth-camera-frame">
              {photoPreview ? <img src={photoPreview} alt="Captured profile" /> : cameraOpen ? <video ref={videoRef} autoPlay playsInline muted /> : <UserRound size={62} strokeWidth={1.3} />}
            </div>
            <div className="patient-auth-camera-actions">
              {photoPreview ? (
                <>
                  <span className="patient-auth-photo-ready"><Check size={16} /> Photo ready</span>
                  <button type="button" className="patient-auth-camera-button secondary" onClick={() => { setPhotoBlob(null); setPhotoPreview(null); void openCamera(); }}><RotateCcw size={16} /> Retake</button>
                </>
              ) : cameraOpen ? (
                <>
                  <button type="button" className="patient-auth-camera-button" onClick={capturePhoto}><Camera size={16} /> Take photo</button>
                  <button type="button" className="patient-auth-camera-button secondary" onClick={stopCamera}><X size={16} /> Cancel</button>
                </>
              ) : (
                <button type="button" className="patient-auth-camera-button" onClick={() => void openCamera()}><Camera size={16} /> Open camera</button>
              )}
            </div>
          </section>
        )}
      </div>
    </div>
  );
};
