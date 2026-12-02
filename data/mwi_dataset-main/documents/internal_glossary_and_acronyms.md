# MWI Pvt. Ltd. — Internal Glossary, Acronyms & Platform Terminology (`internal_glossary_and_acronyms.md`)

**Document ID:** DOC-REF-028  
**Version:** v2.4  
**Effective Date:** 2026-10-20  
**Owner:** Sneha Kulkarni (`EMP-125`), PR & Comms Manager & Shubham Joshi (`EMP-039`), Product Manager  
**Audience:** All MWI Employees, New Hires, Agency Liaisons & Cross-Functional Teams

---

## 1. Corporate & Organizational Terms

| Term / Acronym | Full Expansion & Internal MWI Definition |
| :--- | :--- |
| **MWI** | **Media Wave Interactive Pvt. Ltd.** (`mwi.in`), Indian interactive live-streaming platform headquartered in Indiranagar, Bengaluru. |
| **INR (`₹`)** | Indian Rupee, the sole settlement and accounting currency across `mwi_enterprise.db`, `payouts`, and `transactions`. |
| **UTC** | Coordinated Universal Time; strictly enforced across all MWI databases, logs (`YYYY-MM-DDTHH:MM:SSZ`), emails, and shift rosters. |
| **POP** | Point of Presence; MWI's primary Mumbai video edge POP hosts `ingest-bom-01` through `ingest-bom-04`. |
| **AG-01 .. AG-12** | Unique identifiers for MWI's 12 contracted external Talent Management Agencies (e.g., `AG-02` PixelEdge Talent, `AG-04` Vanguard Creator Management, `AG-09` NovaTalent Agency). |
| **PRJ-01 .. PRJ-15** | Active and completed 2026 corporate initiatives tracked in `projects` (e.g., `PRJ-03` Transcoder Buffer v4.2 Upgrade, `PRJ-04` Q4 WebRTC Low-Latency SDK Demo, `PRJ-07` Diwali Festive Gifting Promo). |

---

## 2. Streaming, Video & Infrastructure Acronyms

| Term / Acronym | Definition & Operational Context |
| :--- | :--- |
| **RTMP / RTMPS** | Real-Time Messaging Protocol (over TLS); primary encoder ingest protocol connecting creator OBS sessions to `ingest-bom-01..04`. |
| **HLS** | HTTP Live Streaming; ABR segmented playback format (legacy low-latency HLS averages ~3.8s glass-to-glass latency). |
| **ABR** | Adaptive Bitrate; multi-rendition video ladder (1080p60, 720p60, 480p30, 360p30) emitted by `mwi-transcoder`. |
| **WebRTC** | Web Real-Time Communication (`PRJ-04`); MWI's sub-second SDK achieving 240–285ms glass-to-glass latency. |
| **SFU** | Selective Forwarding Unit; media routing server forwarding Simulcast RTP streams without full re-encoding. |
| **ICE / TURN** | Interactive Connectivity Establishment / Traversal Using Relays around NAT; UDP-to-TLS/TCP fallback relay architecture for restrictive Indian mobile CGNAT networks. |
| **OOM / ExitCode 137** | Linux Out-Of-Memory kernel kill (`SIGKILL`) triggered when a container exceeds its cgroup memory ceiling (observed in `INC-2026-020` on `ingest-bom-03`). |
| **RSS** | Resident Set Size; physical RAM footprint monitored in Prometheus/Grafana to detect ring-buffer memory leaks early. |
| **ERR_DROP_CONN** | Structured log event in `rtmp_ingest.log` denoting abrupt RTMP broadcaster socket termination. |
| **STREAM_KEY_ROTATED** | Structured log event emitted during forced credential rotation (`INC-2026-019`). |

---

## 3. Monetization, Finance & Tax Terms

| Term / Acronym | Definition & Operational Context |
| :--- | :--- |
| **MWI Gems (`MWI_GEMS`)** | Prepaid virtual wallet currency purchased by viewers via UPI/cards and redeemed on platform emotes and perks. |
| **Super-Crown (`SUPER_CROWN`)** | Real-time live-stream patronage gift carrying a flat 10% platform fee (90% net creator share before TDS). |
| **KYC** | Know Your Customer; identity verification (`VERIFIED`, `PENDING`, `REJECTED`) validated via automated OCR (`PRJ-02`), PAN, GSTIN, and ₹1 bank penny-drop. |
| **70/30 Split** | Standard Partner advertising revenue share (70% creator / 30% MWI). Any override > 70% requires written VP sign-off (`EMP-001`). |
| **60/40 Split** | Standard Affiliate advertising revenue share (60% creator / 40% MWI). |
| **TDS (Sec 194J / 194O)** | Tax Deducted at Source under the Indian Income Tax Act on creator payouts and agency service commissions (`SAC 998361`). |
| **`PG_ERR_4092`** | Payment Gateway Error Code for **Chargeback Reversal Timeout / Bank Hold** (`Payment_Gateway_Integration_Spec.pdf`). |
| **TAM** | Technical Account Manager (external acquiring-bank / payment-gateway escalation contact). |

---

## 4. Trust & Safety, Legal & Security Governance Terms

| Formal Policy Term | Plain-Language Meaning & Policy Mapping |
| :--- | :--- |
| **Unannounced Algorithmic Discovery Attenuation** | Covertly suppressing a creator's search, browse, or recommendation visibility without formal notification (`Community_Guidelines_and_Transparency_Report.pdf` — strictly prohibited; stored in `channel_status.discovery_throttle_flag`). |
| **Velocity-Based Micro-Transaction Circuit Breaker** | Automated anti-fraud threshold freezing creator disbursements whenever gifting exceeds ₹25,000 within 10 minutes (`Trust_and_Safety_Anti_Fraud_Policy.pdf`). |
| **Non-Production Environment Isolation & PII Egress Controls** | Strict separation preventing production financial records or PII from residing in staging/demo buckets (`Cloud_Configuration_Standard.pdf` §4.2). |
| **Executive Risk Acceptance & Pre-Deployment Sign-Off** | Formal co-signed written waiver by VP of Engineering (`EMP-002`) and Legal (`EMP-050`) required for any temporary security exception (`Data_Breach_Response_Playbook.pdf`). |
| **WORM** | Write-Once-Read-Many immutable log retention (`Data_Retention_and_Audit_Logging_Policy.pdf`, 7-year retention, `pg-audit-guard` DELETE protection). |
| **DPDP Act** | India's Digital Personal Data Protection Act governing personal data breach notifications and retention compliance. |
| **DMCA / ISRC** | Digital Millennium Copyright Act takedown compliance / International Standard Recording Code (`Copyright_and_DMCA_Compliance_SOP.pdf`). |
| **SEV-1 / SEV-2 / SEV-3** | Incident severity tiers (`SEV-1` triggers mandatory 2-hour user notification window). |
| **`prod-sec-admin`** | Elevated `role_permissions` scope required to alter S3 bucket ACLs or IAM egress controls. |
| **`fraud-override`** | `role_permissions` scope permitting Trust & Safety analysts to clear automated payout holds in `fraud_overrides` (subject to conflict-of-interest recusal). |


---

## 5. Database Tables & Log Artifact Quick Reference

| Artifact / Table | Primary Purpose | Authoritative Identifier / Key |
| :--- | :--- | :--- |
| `employees` | 60+ internal staff directory with `workstation_ip` (`10.42.x.x`) | `emp_id` (`EMP-001`..`EMP-125`) |
| `role_permissions` | Granular RBAC grants & `revoked_at` timestamps | `perm_id` (`PERM-xxxx`) |
| `creators` & `agencies` | 120 creators & 12 talent agencies (`ad_split_pct`, `kyc_status`) | `creator_id` (`CR-xxx`), `agency_id` (`AG-xx`) |
| `channel_status` | Live state, strike count & undocumented `discovery_throttle_flag` | `creator_id` |
| `dmca_strikes` | Copyright notices & 90-day rolling strike history | `strike_id` (`STR-xxx`) |
| `transactions` & `payouts` | Viewer purchases (`MWI_GEMS`, `SUPER_CROWN`, `SUBSCRIPTION`) & settlements | `txn_id`, `payout_id` (`PAY-xxxx`) |
| `fraud_overrides` | Manual analyst overrides clearing automated velocity holds | `override_id` (`OVR-xxx`) |
| `incidents` | SEV-1/2/3 tracking (`detected_at` vs `notified_at`) | `incident_id` (`INC-2026-xxx`) |
| `rtmp_ingest.log` | Stream lifecycle, `ERR_DROP_CONN`, `STREAM_KEY_ROTATED` | Timestamp + line number |
| `cloud_acl_audit.json` | S3 bucket ACL changes (`PUT_BUCKET_ACL`) & `GET_OBJECT` audit | NDJSON record + line number |
| `moderation_audit.log` | Flag updates (`discovery_throttle_flag`) & `pg-audit-guard` blocks | Timestamp + line number |
| `auth_access.log` | `VPN_SSO`, `sshd`, and `pam_unix` workstation logins | Timestamp + line number |
| `payment_gateway.csv` | Acquiring gateway events & `PG_ERR_*` failure codes | `txn_id` / `gateway_ref` |
| `gifting_events.csv` | Real-time Super-Crown velocity & `viewer_ip` telemetry | `viewer_id` + `timestamp_utc` |
