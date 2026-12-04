# Data Flow (Screen ↔ Data Source)

```mermaid
%%{init:{'theme':'base','themeVariables':{'background':'#060810','primaryColor':'#0c1a30','primaryTextColor':'#7dd3fc','primaryBorderColor':'#0e3a6e','edgeLabelBackground':'#0c1a30','lineColor':'#334155','secondaryColor':'#0f172a','clusterBkg':'#060c18','clusterBorder':'#1e3a5f','fontFamily':'JetBrains Mono','fontSize':'14'}}}%%
graph LR
  classDef ssr fill:#0d1a0d,stroke:#16a34a,color:#86efac
  classDef ctrl fill:#042f2e,stroke:#0d9488,color:#5eead4
  classDef csr fill:#2d1200,stroke:#c2410c,color:#fb923c
  classDef ssg fill:#1a0d1a,stroke:#7c3aed,color:#c4b5fd
  classDef isr fill:#1a1a0d,stroke:#ca8a04,color:#fde047
  classDef ppr fill:#0d1a2d,stroke:#2563eb,color:#93c5fd
  classDef unk fill:#1a1a1a,stroke:#6b7280,color:#9ca3af
  classDef pkg fill:#0c1018,stroke:#475569,color:#cbd5e1
  classDef ext fill:#2d1a06,stroke:#d97706,color:#fcd34d
  classDef muted fill:#0a0d14,stroke:#374151,color:#64748b,stroke-dasharray: 3 3
  classDef hdr fill:#06080f,stroke:#1e3a5f,color:#7dd3fc
  classDef apiAxios fill:#1a0d1a,stroke:#a855f7,color:#e9d5ff
  classDef apiFetch fill:#0d1a1a,stroke:#06b6d4,color:#a5f3fc
  classDef apiQuery fill:#1a0d0d,stroke:#f43f5e,color:#fecdd3
  route_frontend_src_App_tsx__["/ · CSR"]:::csr
  ep_POST__api_v1_interview_detect_language["POST /api/v1/interview/detect-language → fetch"]:::apiFetch
  ep_POST__api_v1_abdm_generate_otp["POST /api/v1/abdm/generate-otp → fetch"]:::apiFetch
  ep_POST__api_v1_abdm_verify_otp["POST /api/v1/abdm/verify-otp → fetch"]:::apiFetch
  subgraph LOGIN_API["📄 /login"]
    route_frontend_src_App_tsx__login["login · CSR"]:::csr
  end
  subgraph PROFILE_API["📄 /profile"]
    route_frontend_src_App_tsx__profile["profile · CSR"]:::csr
  end
  subgraph D4_API["📄 /d4"]
    route_frontend_src_App_tsx__d4["d4 · CSR"]:::csr
    subgraph D4_UPLOAD_API["📄 /upload"]
      route_frontend_src_App_tsx__d4_upload["upload · CSR"]:::csr
    end
    subgraph D4_RECORDS_API["📄 /records"]
      route_frontend_src_App_tsx__d4_records["records · CSR"]:::csr
    end
  end
  subgraph UPLOAD_DOCUMENT_API["📄 /upload-document"]
    route_frontend_src_App_tsx__upload_document["upload-document · CSR"]:::csr
    ep_POST______mobile_upload_session["POST ${…}/mobile-upload/session ⟿ fetch"]:::apiFetch
    ep_GET______mobile_upload_ip["GET ${…}/mobile-upload/ip ⟿ fetch"]:::apiFetch
    ep_GET______mobile_upload_session_____["GET ${…}/mobile-upload/session/${…} ⟿ fetch"]:::apiFetch
    ep_POST__api_v1_ocr_process_document["POST /api/v1/ocr/process-document → fetch"]:::apiFetch
  end
  subgraph SCAN_DOCUMENT_API["📄 /scan-document"]
    route_frontend_src_App_tsx__scan_document["scan-document · CSR"]:::csr
  end
  subgraph RECORDS_API["📄 /records"]
    route_frontend_src_App_tsx__records["records · CSR"]:::csr
  end
  subgraph PAST_RECORDS_API["📄 /past-records"]
    route_frontend_src_App_tsx__past_records["past-records · CSR"]:::csr
  end
  subgraph CONSULTATION_API["📄 /consultation"]
    route_frontend_src_App_tsx__consultation["consultation · CSR"]:::csr
    ep_GET__api_v1_kiosk_session["GET /api/v1/kiosk/session → fetch"]:::apiFetch
    ep_POST__api_v1_dialogue_stream_turn["POST /api/v1/dialogue/stream-turn → fetch"]:::apiFetch
    ep_POST__api_v1_interview_stream["POST /api/v1/interview/stream → fetch"]:::apiFetch
    ep_POST__api_v1_interview_turn["POST /api/v1/interview/turn → fetch"]:::apiFetch
  end
  subgraph VOICE_INTERVIEW_API["📄 /voice-interview"]
    route_frontend_src_App_tsx__voice_interview["voice-interview · CSR"]:::csr
  end
  subgraph MOBILE_UPLOAD_API["📄 /mobile-upload"]
    route_frontend_src_App_tsx__mobile_upload["mobile-upload · CSR"]:::csr
    ep_GET_session["GET session → axios"]:::apiAxios
    ep_POST______mobile_upload_session______file["POST ${…}/mobile-upload/session/${…}/file ⟿ fetch"]:::apiFetch
  end
  subgraph __API["📄 /*"]
    route_frontend_src_App_tsx___["* · CSR"]:::csr
  end
  route_frontend_src_App_tsx__ --> ep_POST__api_v1_interview_detect_language
  route_frontend_src_App_tsx__ --> ep_POST__api_v1_abdm_generate_otp
  route_frontend_src_App_tsx__ --> ep_POST__api_v1_abdm_verify_otp
  route_frontend_src_App_tsx__upload_document -.-> ep_POST______mobile_upload_session
  route_frontend_src_App_tsx__upload_document -.-> ep_GET______mobile_upload_ip
  route_frontend_src_App_tsx__upload_document -.-> ep_GET______mobile_upload_session_____
  route_frontend_src_App_tsx__upload_document --> ep_POST__api_v1_ocr_process_document
  route_frontend_src_App_tsx__consultation --> ep_GET__api_v1_kiosk_session
  route_frontend_src_App_tsx__consultation --> ep_POST__api_v1_dialogue_stream_turn
  route_frontend_src_App_tsx__consultation --> ep_POST__api_v1_interview_stream
  route_frontend_src_App_tsx__consultation --> ep_POST__api_v1_interview_turn
  route_frontend_src_App_tsx__mobile_upload --> ep_GET_session
  route_frontend_src_App_tsx__mobile_upload -.-> ep_POST______mobile_upload_session______file
```
