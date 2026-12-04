# Screen–Component Mapping

```mermaid
%%{init:{'theme':'base','themeVariables':{'background':'#060810','primaryColor':'#0c1a30','primaryTextColor':'#7dd3fc','primaryBorderColor':'#0e3a6e','edgeLabelBackground':'#0c1a30','lineColor':'#334155','secondaryColor':'#0f172a','clusterBkg':'#060c18','clusterBorder':'#1e3a5f','fontFamily':'JetBrains Mono','fontSize':'14'},'flowchart':{'nodeSpacing':40,'rankSpacing':24,'padding':8}}}%%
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
  route_frontend_src_App_tsx__["/ · CSR<br/>🔗 /"]:::csr
  file_component_frontend_src_pages_ScreenD_Qr_tsx_ScreenD_Qr["📂 frontend/src/pages<br/>📄 ScreenD_Qr.tsx"]:::pkg
  route_frontend_src_App_tsx__ --> file_component_frontend_src_pages_ScreenD_Qr_tsx_ScreenD_Qr
  subgraph LOGIN_T["📄 /login"]
    route_frontend_src_App_tsx__login["login · CSR<br/>🔗 /login"]:::csr
  end
  leaf_route_frontend_src_App_tsx__profile["profile · CSR<br/>🔗 /profile<br/>📂 frontend/src/pages<br/>📄 ScreenD4_PatientProfile.tsx"]:::csr
  subgraph D4_T["📄 /d4"]
    route_frontend_src_App_tsx__d4["d4 · CSR<br/>🔗 /d4"]:::csr
    subgraph D4_UPLOAD_T["📄 /upload"]
      route_frontend_src_App_tsx__d4_upload["upload · CSR<br/>🔗 /d4/upload"]:::csr
    end
    subgraph D4_RECORDS_T["📄 /records"]
      route_frontend_src_App_tsx__d4_records["records · CSR<br/>🔗 /d4/records"]:::csr
    end
  end
  D4_UPLOAD_T ~~~ D4_RECORDS_T
  leaf_route_frontend_src_App_tsx__upload_document["upload-document · CSR<br/>🔗 /upload-document<br/>📂 frontend/src/pages<br/>📄 ScreenD4_UploadDocument.tsx"]:::csr
  subgraph SCAN_DOCUMENT_T["📄 /scan-document"]
    route_frontend_src_App_tsx__scan_document["scan-document · CSR<br/>🔗 /scan-document"]:::csr
  end
  leaf_route_frontend_src_App_tsx__records["records · CSR<br/>🔗 /records<br/>📂 frontend/src/pages<br/>📄 ScreenD4_Records.tsx"]:::csr
  subgraph PAST_RECORDS_T["📄 /past-records"]
    route_frontend_src_App_tsx__past_records["past-records · CSR<br/>🔗 /past-records"]:::csr
  end
  leaf_route_frontend_src_App_tsx__consultation["consultation · CSR<br/>🔗 /consultation<br/>📂 frontend/src/pages<br/>📄 ScreenD_Chatbot.tsx"]:::csr
  subgraph VOICE_INTERVIEW_T["📄 /voice-interview"]
    route_frontend_src_App_tsx__voice_interview["voice-interview · CSR<br/>🔗 /voice-interview"]:::csr
  end
  leaf_route_frontend_src_App_tsx__mobile_upload["mobile-upload · CSR<br/>🔗 /mobile-upload<br/>📂 frontend/src/pages<br/>📄 MobileUploadPage.tsx"]:::csr
  subgraph __T["📄 /*"]
    route_frontend_src_App_tsx___["* · CSR<br/>🔗 /*"]:::csr
  end
  LOGIN_T ~~~ leaf_route_frontend_src_App_tsx__profile ~~~ D4_T ~~~ leaf_route_frontend_src_App_tsx__upload_document ~~~ SCAN_DOCUMENT_T ~~~ leaf_route_frontend_src_App_tsx__records ~~~ PAST_RECORDS_T ~~~ leaf_route_frontend_src_App_tsx__consultation ~~~ VOICE_INTERVIEW_T ~~~ leaf_route_frontend_src_App_tsx__mobile_upload ~~~ __T
```
