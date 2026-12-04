import React, { useState, useRef, useEffect } from 'react';
import {
  ArrowLeft,
  MessageSquare,
  CheckCircle,
  Camera,
  Upload,
  X,
  ArrowRight,
  AlertTriangle,
  FileText,
  Pill,
  Activity,
  Sparkles,
  RefreshCw,
  Building2,
  Calendar,
  UserCheck,
  Code2,
  Copy,
  Check,
} from 'lucide-react';
import { LoadingIndicator } from '@/components/LoadingIndicator';
import { AbdmLogo } from '@/assets/AbdmLogo';
import { useTranslation } from '@/hooks/useTranslation';
import { QRCodeSVG } from 'qrcode.react';
import { AbhaProfile } from '@/types/abha';
import '@/styles/screen_d4_upload.css';

interface ScreenD4UploadDocumentProps {
  profile?: AbhaProfile | null;
  onBack?: () => void;
  onProceedConsultation?: (documentContext?: any) => void;
}

export const ScreenD4_UploadDocument: React.FC<ScreenD4UploadDocumentProps> = ({
  profile,
  onBack,
  onProceedConsultation,
}) => {
  const { t } = useTranslation();
  const fileInputRef = useRef<HTMLInputElement>(null);
  const cameraInputRef = useRef<HTMLInputElement>(null);
  const videoRef = useRef<HTMLVideoElement>(null);

  // Active Patient Name (Dynamic from Supabase)
  const patientName = profile?.name || 'Ayushman Beneficiary';
  const patientId = profile?.patientId || '';

  // Upload & Camera State
  const [stream, setStream] = useState<MediaStream | null>(null);
  const [cameraError, setCameraError] = useState<string | null>(null);
  const [isProcessing, setIsProcessing] = useState(false);
  const [isFlashing, setIsFlashing] = useState(false);
  const [capturedSnapshotUrl, setCapturedSnapshotUrl] = useState<string | null>(null);
  const [scanStatusStage, setScanStatusStage] = useState('Capturing high-res frame...');
  const [qualityWarning, setQualityWarning] = useState<{
    message: string;
    score?: number;
    reasons?: string[];
  } | null>(null);
  const [failedScan, setFailedScan] = useState<{ file: File; previewUrl: string; message: string } | null>(null);
  const [uploadedDoc, setUploadedDoc] = useState<{
    name: string;
    previewUrl: string;
    ocrResult?: any;
  } | null>(null);
  const [showRawJson, setShowRawJson] = useState(false);
  const [copiedJson, setCopiedJson] = useState(false);

  // QR Mobile Upload State
  const [showQrModal, setShowQrModal] = useState(false);
  const [qrUrl, setQrUrl] = useState<string | null>(null);
  const [qrError, setQrError] = useState<string | null>(null);
  const [qrPollingIntervalId, setQrPollingIntervalId] = useState<ReturnType<typeof setInterval> | null>(null);

  const getApiBase = () => '/api/v1';

  const handleCopyJson = (data: any) => {
    try {
      const jsonStr = JSON.stringify(data, null, 2);
      navigator.clipboard.writeText(jsonStr);
      setCopiedJson(true);
      setTimeout(() => setCopiedJson(false), 2000);
    } catch (e) {
      console.warn('Failed to copy JSON:', e);
    }
  };

  // 1. Automatically Start Camera on Mount
  useEffect(() => {
    let currentStream: MediaStream | null = null;
    let isMounted = true;

    async function startCamera() {
      if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
        if (isMounted) setCameraError('Camera API not supported in this browser. Please upload a file instead.');
        return;
      }

      // Try progressively relaxed constraints until one succeeds
      const attempts = [
        // Attempt 1: Environment-facing camera (rear cam on mobile, standard on desktop)
        { video: { facingMode: { ideal: 'environment' }, width: { ideal: 1920 }, height: { ideal: 1080 } } },
        // Attempt 2: Any camera, still high-res
        { video: { width: { ideal: 1920 }, height: { ideal: 1080 } } },
        // Attempt 3: Any camera, no resolution preference
        { video: true },
      ];

      let lastError: any = null;
      for (const constraints of attempts) {
        try {
          const mediaStream = await navigator.mediaDevices.getUserMedia(constraints);
          if (!isMounted) {
            mediaStream.getTracks().forEach((t) => t.stop());
            return;
          }
          currentStream = mediaStream;
          setStream(mediaStream);
          setCameraError(null);
          if (videoRef.current) {
            videoRef.current.srcObject = mediaStream;
            videoRef.current.play().catch((err) => console.warn('Video play error:', err));
          }
          return; // Success — stop trying
        } catch (err: any) {
          lastError = err;
          console.warn('Camera attempt failed, trying fallback:', err?.name, err?.message);
        }
      }

      // All attempts failed
      if (isMounted) {
        const reason = lastError?.name === 'NotAllowedError'
          ? 'Camera permission was denied. Please allow camera access in your browser settings.'
          : lastError?.name === 'NotFoundError'
          ? 'No camera device found. Please connect a camera or upload a file instead.'
          : `Camera unavailable: ${lastError?.message || 'Unknown error'}. You can upload a file instead.`;
        setCameraError(reason);
      }
    }

    startCamera();

    return () => {
      isMounted = false;
      if (currentStream) {
        currentStream.getTracks().forEach((track) => track.stop());
      }
    };
  }, []);

  // Sync stream → video element (handles race where ref wasn't ready when getUserMedia resolved)
  useEffect(() => {
    if (stream && videoRef.current && !capturedSnapshotUrl) {
      if (videoRef.current.srcObject !== stream) {
        videoRef.current.srcObject = stream;
        videoRef.current.play().catch((err) => console.warn('Video sync play error:', err));
      }
    }
  }, [stream, capturedSnapshotUrl]);

  // 2. Trigger Mobile QR Upload
  const handleUploadFromDeviceClick = async () => {
    if (isProcessing) return;
    if (!patientId) {
      setQualityWarning({ message: 'Your patient session is missing. Please sign in again before uploading a document.' });
      return;
    }
    
    setIsProcessing(true);
    setQrError(null);
    setCameraError(null);
    setFailedScan(null);
    setQualityWarning(null);
    setCapturedSnapshotUrl(null);
    setUploadedDoc(null);
    setScanStatusStage('Initializing secure mobile link...');
    
    try {
      // Create session (Link to active patient profile)
      const sessionFormData = new FormData();
      sessionFormData.append('patient_id', patientId);
      const res = await fetch(`${getApiBase()}/mobile-upload/session`, { 
        method: 'POST',
        body: sessionFormData
      });
      if (!res.ok) {
        const failure = await res.json().catch(() => null);
        throw new Error(failure?.detail || 'Failed to create mobile upload session.');
      }
      const data = await res.json();
      
      // Fetch dynamic IP so the QR code ALWAYS works on the local network
      let dynamicIp = window.location.hostname;
      try {
        const ipRes = await fetch(`${getApiBase()}/mobile-upload/ip`);
        if (ipRes.ok) {
          const ipData = await ipRes.json();
          dynamicIp = ipData.ip;
        }
      } catch (err) {
        console.warn('Failed to fetch dynamic IP, falling back to hostname');
      }

      // Determine public QR URL: auto-detect if running on ANY non-localhost domain, otherwise check VITE_NGROK_URL, fallback to local IP
      let finalQrUrl = '';
      const isLocalhost = window.location.hostname === 'localhost' || window.location.hostname === '127.0.0.1';
      
      if (!isLocalhost) {
        // Automatically works on ngrok, Cloudflare tunnels, Vercel, or any custom domain
        finalQrUrl = `${window.location.origin}/mobile-upload?session=${data.session_id}`;
      } else if ((import.meta as any).env && (import.meta as any).env.VITE_NGROK_URL) {
        finalQrUrl = `${(import.meta as any).env.VITE_NGROK_URL}/mobile-upload?session=${data.session_id}`;
      } else {
        finalQrUrl = `http://${dynamicIp}:${window.location.port || '3000'}/mobile-upload?session=${data.session_id}`;
      }
      
      setQrUrl(finalQrUrl);
      setShowQrModal(true);
      
      // Start polling
      const interval = setInterval(async () => {
        try {
          const pollRes = await fetch(`${getApiBase()}/mobile-upload/session/${data.session_id}`);
          if (!pollRes.ok) {
            clearInterval(interval);
            setQrPollingIntervalId(null);
            setShowQrModal(false);
            setIsProcessing(false);
            setCameraError(pollRes.status === 404
              ? 'Mobile upload link expired. Generate a new QR code.'
              : 'Could not check mobile upload status. Generate a new QR code.');
          } else {
            const pollData = await pollRes.json();
            setQrError(pollData.error || null);
            if (pollData.status === 'complete' && pollData.result) {
              clearInterval(interval);
              setShowQrModal(false);
              setQrUrl(null);
              setQrPollingIntervalId(null);
              
              setUploadedDoc({
                name: 'Uploaded via Mobile',
                previewUrl: '',
                ocrResult: pollData.result,
              });
              setIsProcessing(false);
            } else if (pollData.status === 'error' || pollData.status === 'quality_rejected') {
              clearInterval(interval);
              setShowQrModal(false);
              setIsProcessing(false);
              setCameraError('Mobile upload failed: ' + (pollData.error || 'Unknown error'));
            }
          }
        } catch {
          setQrError('Could not check the mobile upload. MediKiosk will try again.');
        }
      }, 2000);
      
      setQrPollingIntervalId(interval);
      
    } catch (err) {
      console.error(err);
      setCameraError(err instanceof Error ? err.message : 'Could not start mobile upload session.');
      setIsProcessing(false);
    }
  };

  // Cleanup polling on unmount
  useEffect(() => {
    return () => {
      if (qrPollingIntervalId) clearInterval(qrPollingIntervalId);
    };
  }, [qrPollingIntervalId]);

  // 3. Process File (from device or camera snapshot)
  const handleFileSelected = async (file: File, frameDataUrl?: string) => {
    if (!patientId) {
      setQualityWarning({ message: 'Your patient session is missing. Please sign in again before uploading a document.' });
      return;
    }
    setIsProcessing(true);
    setQualityWarning(null);
    setFailedScan(null);
    setUploadedDoc(null);
    setScanStatusStage('Scanning document frame...');

    const previewUrl = frameDataUrl || URL.createObjectURL(file);
    setCapturedSnapshotUrl(previewUrl);

    // Multi-stage status progression ticker
    const timer1 = setTimeout(() => {
      setScanStatusStage('Analyzing with Multimodal Vision AI...');
    }, 1100);

    const timer2 = setTimeout(() => {
      setScanStatusStage('Digitizing Clinical Entities & NAMASTE...');
    }, 2400);

    try {
      const formData = new FormData();
      formData.append('file', file);
      formData.append('patient_id', patientId);

      const response = await fetch('/api/v1/ocr/process-document', {
        method: 'POST',
        body: formData,
      });

      if (!response.ok) {
        const message = response.status === 503 ? 'The document scan could not be saved.'
          : response.status === 401 ? 'Your patient session has ended. Please sign in again.'
          : 'The document scan could not be completed.';
        setFailedScan({ file, previewUrl, message });
        return;
      }
      const ocrData = await response.json();

      if (ocrData.status === 'quality_rejected' || ocrData.retake_required) {
        setQualityWarning({
          message: ocrData.message || 'Image was blurry or unreadable. Please hold steady and retake.',
          score: ocrData.quality_score,
          reasons: ocrData.quality_reasons,
        });
      } else if (ocrData.status === 'completed' && ocrData.extracted_data) {
        setUploadedDoc({ name: file.name, previewUrl, ocrResult: ocrData });
      } else {
        throw new Error('Scan returned no results');
      }
    } catch {
      setFailedScan({ file, previewUrl, message: 'The document scan could not be completed.' });
    } finally {
      clearTimeout(timer1);
      clearTimeout(timer2);
      setIsProcessing(false);
    }
  };

  // 4. Capture Frame from Camera with Flash & Freeze
  const handleCaptureSnapshot = () => {
    if (isProcessing || !videoRef.current) return;

    // Trigger shutter flash
    setIsFlashing(true);
    setTimeout(() => setIsFlashing(false), 150);

    const canvas = document.createElement('canvas');
    canvas.width = videoRef.current.videoWidth || 1280;
    canvas.height = videoRef.current.videoHeight || 720;
    const ctx = canvas.getContext('2d');
    if (ctx) {
      ctx.drawImage(videoRef.current, 0, 0, canvas.width, canvas.height);
      const dataUrl = canvas.toDataURL('image/jpeg', 0.95);
      setCapturedSnapshotUrl(dataUrl);

      canvas.toBlob(
        (blob) => {
          if (blob) {
            const capturedFile = new File([blob], `scan_${Date.now()}.jpg`, { type: 'image/jpeg' });
            handleFileSelected(capturedFile, dataUrl);
          }
        },
        'image/jpeg',
        0.92
      );
    }
  };

  // Reset / Scan Another
  const handleResetScan = () => {
    setCapturedSnapshotUrl(null);
    setUploadedDoc(null);
    setQualityWarning(null);
    setFailedScan(null);
    if (videoRef.current && stream) {
      videoRef.current.srcObject = stream;
      videoRef.current.play().catch(() => {});
    }
  };

  // Helpers for Extracted Clinical Findings Display
  const extData = uploadedDoc?.ocrResult?.extracted_data || {};
  const medicationsList: any[] = Array.isArray(extData.medications) ? extData.medications : [];
  const diagnosesList: any[] = Array.isArray(extData.diagnoses) ? extData.diagnoses : [];
  const labList: any[] = Array.isArray(extData.lab_investigations) ? extData.lab_investigations : [];
  const ayurAssessment = extData.ayurvedic_assessment || null;

  const getDocTypeDisplay = (rawType?: string) => {
    const type = rawType || extData.document_type || 'prescription';
    if (type === 'lab_report') return 'Diagnostic Lab Report';
    if (type === 'ayurvedic_prescription') return 'Ayurvedic Prescription';
    if (type === 'discharge_summary') return 'Hospital Discharge Summary';
    return 'Medical Prescription';
  };

  return (
    <div className="figma-screen-upload">
      {/* Hidden File Inputs */}
      <input
        type="file"
        ref={fileInputRef}
        style={{ display: 'none' }}
        accept="image/jpeg,image/png,image/webp"
        onChange={(e) => {
          if (e.target.files && e.target.files[0]) {
            handleFileSelected(e.target.files[0]);
          }
        }}
      />
      <input
        type="file"
        ref={cameraInputRef}
        style={{ display: 'none' }}
        accept="image/*"
        capture="environment"
        onChange={(e) => {
          if (e.target.files && e.target.files[0]) {
            handleFileSelected(e.target.files[0]);
          }
        }}
      />

      {/* 1. TOP HEADER BAR */}
      <header className="figma-upload-header">
        <button
          type="button"
          className="figma-upload-back-btn"
          onClick={onBack}
          aria-label="Back"
        >
          <ArrowLeft size={24} strokeWidth={2.5} />
        </button>

        {/* Center Brand Group: WELCOME TO + MediKiosk + Patient Name */}
        <div className="figma-upload-center-brand">
          <span className="figma-upload-welcome-text">WELCOME TO</span>
          <div className="figma-upload-brand-logo">
            <span className="figma-upload-brand-medi">Medi</span>
            <span className="figma-upload-brand-kiosk">Kiosk</span>
          </div>
          <h1 className="figma-upload-patient-name">{patientName}</h1>
        </div>

        <div className="figma-upload-abdm-wrapper">
          <AbdmLogo size={64} />
        </div>
      </header>

      {failedScan && (
        <div className="figma-upload-warning-card" role="alert">
          <AlertTriangle size={24} />
          <div className="figma-upload-warning-text">
            <strong>{failedScan.message}</strong>
            <p>Retry this scan or choose another image.</p>
          </div>
          <button
            type="button"
            className="figma-warning-dismiss-btn"
            onClick={() => void handleFileSelected(failedScan.file, failedScan.previewUrl)}
          >
            {t('visit_retry')}
          </button>
        </div>
      )}

      {/* Quality Triage Warning Alert */}
      {qualityWarning && (
        <div className="figma-upload-warning-card" role="alert">
          <AlertTriangle size={24} color="#d97706" style={{ flexShrink: 0, marginTop: 2 }} />
          <div className="figma-upload-warning-text">
            <strong>
              Image Quality Triage Notice{' '}
              {qualityWarning.score !== undefined ? `(${Math.round(qualityWarning.score)}% Legible)` : ''}
            </strong>
            <p>{qualityWarning.message}</p>
            {qualityWarning.reasons && qualityWarning.reasons.length > 0 && (
              <div className="figma-warning-reasons">
                {qualityWarning.reasons.map((reason, idx) => (
                  <span key={idx} className="figma-warning-chip">
                    {reason}
                  </span>
                ))}
              </div>
            )}
          </div>
          <button
            type="button"
            className="figma-warning-dismiss-btn"
            onClick={handleResetScan}
          >
            <RefreshCw size={14} style={{ display: 'inline', marginRight: 4 }} />
            Try Again
          </button>
        </div>
      )}

      {/* 2. CAMERA SCAN VIEWFINDER (Freezes on Snapshot) */}
      <div className="figma-upload-scan-frame">
        <div className="figma-upload-scan-viewfinder">
          {capturedSnapshotUrl ? (
            <img
              src={capturedSnapshotUrl}
              alt="Frozen Capture"
              className="figma-upload-scan-video"
            />
          ) : (
            <video
              ref={videoRef}
              autoPlay
              playsInline
              muted
              className="figma-upload-scan-video"
              onLoadedMetadata={() => videoRef.current?.play()}
            />
          )}

          {/* Shutter Flash Effect */}
          <div className={`figma-shutter-flash ${isFlashing ? 'active' : ''}`} />

          {/* In-Viewfinder Scanning Laser & HUD Overlay */}
          {isProcessing && (
            <div className="figma-scan-hud-overlay">
              <div className="figma-scanner-laser" />
              <div className="figma-scan-target-box">
                <div className="figma-scan-corner tl" />
                <div className="figma-scan-corner tr" />
                <div className="figma-scan-corner bl" />
                <div className="figma-scan-corner br" />
              </div>
              <div className="figma-scan-hud-badge">
                <LoadingIndicator size="large" variant="spinner" ariaLabel="Processing document" />
                <div className="figma-scan-hud-text">
                  <span className="figma-scan-hud-title">{scanStatusStage}</span>
                  <span className="figma-scan-hud-sub">
                    {scanStatusStage.startsWith('Initializing') ? 'Preparing your phone upload' : 'Extracting and saving your record'}
                  </span>
                </div>
              </div>
            </div>
          )}

          {/* Camera Access Fallback Notice */}
          {cameraError && !capturedSnapshotUrl && (
            <div className="figma-camera-fallback-notice">
              <span>{cameraError}</span>
            </div>
          )}
        </div>

        {/* Scan Frame Bottom Action Bar */}
        <div className="figma-upload-scan-controls">
          <button
            type="button"
            className="figma-upload-scan-snap-btn"
            onClick={handleCaptureSnapshot}
            disabled={isProcessing}
          >
            {isProcessing ? (
              <>
                <LoadingIndicator className="figma-upload-inline-loader" size="small" variant="spinner" ariaLabel="Digitizing document" />
                {scanStatusStage.startsWith('Initializing') ? 'Preparing Phone Upload...' : 'Digitizing Document...'}
              </>
            ) : (
              <>
                <Camera size={22} style={{ marginRight: 8 }} />
                Capture & Scan Document
              </>
            )}
          </button>

          <button
            type="button"
            className="figma-upload-scan-device-btn"
            onClick={handleUploadFromDeviceClick}
            disabled={isProcessing}
          >
            <Upload size={18} style={{ marginRight: 6 }} />
            Upload from Device
          </button>
        </div>
      </div>

      {/* 3. CLEAN DIGITIZED PRESCRIPTION & CLINICAL FINDINGS REVIEW PANEL */}
      {uploadedDoc && !isProcessing && (
        <div className="figma-prescription-review-panel">
          {/* Header Summary */}
          <div className="figma-review-header">
            <div className="figma-review-header-left">
              {uploadedDoc.previewUrl ? (
                <img src={uploadedDoc.previewUrl} alt="Preview" className="figma-review-thumb" />
              ) : (
                <FileText className="figma-review-thumb" aria-hidden="true" />
              )}
              <div className="figma-review-meta">
                <span className="figma-review-title">{getDocTypeDisplay()}</span>
                <span className="figma-review-subtitle">
                  {extData.clinic_or_hospital || 'Outpatient Facility'} {extData.document_date ? `• ${extData.document_date}` : ''}
                </span>
                <div className="figma-review-badges">
                  <span className="figma-review-badge type">
                    <CheckCircle size={12} /> Scan complete
                  </span>
                  {uploadedDoc.ocrResult?.quality_score && (
                    <span className="figma-review-badge score">
                      {Math.round(uploadedDoc.ocrResult.quality_score)}% Legibility
                    </span>
                  )}
                  {uploadedDoc.ocrResult?.is_duplicate && (
                    <span className="figma-review-badge dup">⚡ Synced Existing Record</span>
                  )}
                </div>
              </div>
            </div>
          </div>

          {/* Diagnoses & Indications */}
          {(diagnosesList.length > 0 || (extData.chief_complaints && extData.chief_complaints.length > 0)) && (
            <div className="figma-review-section">
              <span className="figma-review-section-title">
                <Activity size={16} color="#9d174d" /> Clinical Diagnoses & Indications
              </span>
              <div className="figma-diag-grid">
                {diagnosesList.map((d: any, idx: number) => (
                  <div key={idx} className="figma-diag-card">
                    <strong>{typeof d === 'string' ? d : d.condition || d.diagnosis}</strong>
                    {d.code && <span className="figma-diag-code">{d.coding_system || 'ICD'}: {d.code}</span>}
                  </div>
                ))}
                {extData.chief_complaints?.map((c: string, idx: number) => (
                  <div key={`cc-${idx}`} className="figma-diag-card" style={{ background: '#f8fafc', borderColor: '#cbd5e1', color: '#334155' }}>
                    <span>Symptom: {c}</span>
                  </div>
                ))}
              </div>
            </div>
          )}

          {/* Prescribed Medications Table */}
          {medicationsList.length > 0 ? (
            <div className="figma-review-section">
              <span className="figma-review-section-title">
                <Pill size={16} color="#1d4ed8" /> Prescribed Medications ({medicationsList.length})
              </span>
              <div className="figma-meds-table-wrapper">
                <table className="figma-meds-table">
                  <thead>
                    <tr>
                      <th>Medicine Name</th>
                      <th>Dosage & Form</th>
                      <th>Frequency / Schedule</th>
                      <th>Duration</th>
                      <th>Intake Instructions</th>
                    </tr>
                  </thead>
                  <tbody>
                    {medicationsList.map((m: any, idx: number) => (
                      <tr key={idx}>
                        <td className="figma-med-name-cell">
                          <span>{typeof m === 'string' ? m : m.name || m.medicine_name}</span>
                          {m.generic_name && <span className="figma-med-generic">{m.generic_name}</span>}
                        </td>
                        <td>
                          {m.dosage ? <span className="figma-med-pill-badge">{m.dosage}</span> : 'As directed'}
                          {m.ayurvedic_form && <span className="figma-med-ayur-badge" style={{ marginLeft: 4 }}>{m.ayurvedic_form}</span>}
                        </td>
                        <td>
                          <strong>{m.frequency || 'Daily'}</strong>
                          {m.kala && <div style={{ fontSize: 11, color: '#166534' }}>Timing: {m.kala}</div>}
                        </td>
                        <td>{m.duration || 'Standard course'}</td>
                        <td style={{ color: '#475569' }}>
                          {m.instructions || (m.anupana ? `With ${m.anupana}` : 'After meals with water')}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          ) : (
            <div className="figma-review-section">
              <span className="figma-review-section-title">
                <FileText size={16} color="#64748b" /> Document Extracted Text
              </span>
              <p style={{ fontSize: 13, color: '#475569', margin: 0 }}>
                {extData.raw_extracted_text || 'Document digitized successfully with clinical entity grounding.'}
              </p>
            </div>
          )}

          {/* Diagnostic Lab Investigations Table */}
          {labList.length > 0 && (
            <div className="figma-review-section">
              <span className="figma-review-section-title">
                <FileText size={16} color="#7c3aed" /> Diagnostic Lab Investigations ({labList.length})
              </span>
              <div className="figma-lab-table-wrapper">
                <table className="figma-lab-table">
                  <thead>
                    <tr>
                      <th>Test Name</th>
                      <th>Observed Value</th>
                      <th>Reference Range</th>
                      <th>Status Flag</th>
                    </tr>
                  </thead>
                  <tbody>
                    {labList.map((l: any, idx: number) => (
                      <tr key={idx}>
                        <td style={{ fontWeight: 600 }}>{l.test_name}</td>
                        <td><strong>{l.observed_value}</strong> {l.unit || ''}</td>
                        <td style={{ color: '#64748b' }}>{l.reference_range || 'N/A'}</td>
                        <td>
                          <span className={`figma-lab-status-badge ${l.abnormal_flag || 'normal'}`}>
                            {l.abnormal_flag || 'NORMAL'}
                          </span>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          {/* AYUSH Constitutional Assessment */}
          {ayurAssessment && (
            <div className="figma-review-section">
              <span className="figma-review-section-title">
                <Sparkles size={16} color="#15803d" /> AYUSH Constitutional Findings & Diet (Pathya-Apathya)
              </span>
              <div className="figma-ayush-box">
                {ayurAssessment.prakriti && (
                  <div className="figma-ayush-row">
                    <span className="figma-ayush-label">Prakriti:</span>
                    <span>{ayurAssessment.prakriti}</span>
                  </div>
                )}
                {ayurAssessment.vikriti && (
                  <div className="figma-ayush-row">
                    <span className="figma-ayush-label">Vikriti (Imbalance):</span>
                    <span>{ayurAssessment.vikriti}</span>
                  </div>
                )}
                {ayurAssessment.agni && (
                  <div className="figma-ayush-row">
                    <span className="figma-ayush-label">Agni Status:</span>
                    <span>{ayurAssessment.agni}</span>
                  </div>
                )}
                {extData.diet_and_lifestyle_advice && extData.diet_and_lifestyle_advice.length > 0 && (
                  <div className="figma-ayush-row" style={{ marginTop: 4 }}>
                    <span className="figma-ayush-label">Diet Advice:</span>
                    <span>{extData.diet_and_lifestyle_advice.join(' • ')}</span>
                  </div>
                )}
              </div>
            </div>
          )}

          {/* 4. Removed Structured LLM JSON Schema for patient view */}

          {/* Actions Bar */}
          <div className="figma-review-actions-bar">
            <button
              type="button"
              className="figma-review-cancel-btn"
              onClick={handleResetScan}
            >
              <RefreshCw size={16} />
              Scan Another Document
            </button>
            <button
              type="button"
              className="figma-review-proceed-btn"
              onClick={() => onProceedConsultation && onProceedConsultation(uploadedDoc)}
            >
              Proceed to AI Consultation <ArrowRight size={18} />
            </button>
          </div>
        </div>
      )}

      {/* QR Code Modal for Mobile Upload */}
      {showQrModal && qrUrl && (
        <div style={{
          position: 'fixed',
          top: 0, left: 0, right: 0, bottom: 0,
          backgroundColor: 'rgba(0, 0, 0, 0.8)',
          zIndex: 9999,
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          backdropFilter: 'blur(8px)',
        }}>
          <div style={{
            backgroundColor: '#ffffff',
            borderRadius: '24px',
            padding: '40px',
            width: '90%',
            maxWidth: '500px',
            textAlign: 'center',
            boxShadow: '0 25px 50px -12px rgba(0, 0, 0, 0.25)',
          }}>
            <h2 style={{ fontSize: '24px', fontWeight: 700, color: '#0f172a', marginBottom: '16px' }}>
              Upload from your Phone
            </h2>
            <p style={{ color: '#475569', marginBottom: '32px', fontSize: '16px' }}>
              Scan this QR code with your mobile device to securely upload a document.
            </p>
            {qrError && <p role="alert">{qrError}</p>}
            
            <div style={{ 
              display: 'inline-block', 
              padding: '24px', 
              backgroundColor: '#f8fafc', 
              borderRadius: '16px',
              border: '1px solid #e2e8f0',
              marginBottom: '32px'
            }}>
              <QRCodeSVG 
                value={qrUrl} 
                size={256} 
                bgColor="#f8fafc" 
                fgColor="#0f172a" 
                level="Q"
              />
            </div>

            <div style={{ marginBottom: '24px', padding: '12px', backgroundColor: '#f1f5f9', borderRadius: '8px', wordBreak: 'break-all', fontSize: '13px', color: '#64748b', textAlign: 'center' }}>
              <span style={{ fontWeight: 600, color: '#334155', display: 'block', marginBottom: '4px' }}>Scanner URL:</span>
              <a href={qrUrl} target="_blank" rel="noopener noreferrer" style={{ color: '#2563eb', textDecoration: 'none' }}>
                {qrUrl}
              </a>
            </div>

            <div className="figma-mobile-upload-wait" style={{ display: 'flex', justifyContent: 'center', marginBottom: '32px', color: '#15803d', fontWeight: 500 }}>
              <LoadingIndicator label="Waiting for mobile upload…" size="small" variant="spinner" />
            </div>

            <button
              onClick={() => {
                setShowQrModal(false);
                setIsProcessing(false);
                if (qrPollingIntervalId) clearInterval(qrPollingIntervalId);
              }}
              style={{
                width: '100%',
                padding: '16px',
                backgroundColor: '#f1f5f9',
                color: '#475569',
                border: 'none',
                borderRadius: '12px',
                fontSize: '16px',
                fontWeight: 600,
                cursor: 'pointer',
              }}
            >
              Cancel
            </button>
          </div>
        </div>
      )}

      {/* 4. BOTTOM FOOTER */}
      <footer className="figma-upload-footer">
        <span className="figma-upload-support-text">{t('contact_support')}</span>
        <button
          type="button"
          className="figma-upload-chat-btn"
          onClick={() => onProceedConsultation && onProceedConsultation(uploadedDoc)}
        >
          {t('chat_here')}
        </button>
      </footer>

      {/* Floating Fast Consultation Action Button */}
      <button
        type="button"
        className="figma-upload-floating-btn"
        onClick={() => onProceedConsultation && onProceedConsultation(uploadedDoc)}
        title="Start Consultation"
        aria-label="Start Consultation"
      >
        <MessageSquare size={36} strokeWidth={2.2} />
      </button>
    </div>
  );
};

export default ScreenD4_UploadDocument;


