# MWI Engineering — Q4 2026 Production Release Checklist (`release_checklist_q4_2026.md`)

**Document ID:** ENG-CHK-2026Q4  
**Version:** v4.2  
**Effective Date:** 2026-10-01  
**Owner:** Vikram Mehta (`EMP-022`), Release Manager  
**Approved By:** Meera Krishnan (`EMP-002`), VP of Engineering  
**Scope:** All Q4 2026 production & partner-demo releases (`PRJ-03`, `PRJ-04`, `PRJ-06`, `PRJ-08`, `PRJ-09`, `PRJ-10`, `PRJ-11`)

---

## 1. Purpose & Release Governance

This checklist enforces uniform engineering reliability, security hygiene, and rollback readiness across all Q4 2026 deployments at Media Wave Interactive Pvt. Ltd. (`mwi.in`). As emphasized in Sprint 22/23 engineering retrospectives (`EM-0059`), high-concurrency festive campaigns (`PRJ-07`) and external partner demonstrations (`PRJ-04`) require strict adherence to every pre-flight gate below—with **zero informal overrides**.

---

## 2. Mandatory Pre-Release Gates (Must Pass Prior to Canary)

### 2.1 Build Artifact & Dependency Hygiene
- [ ] **Signed Immutable Image / Tag:** Release build tagged cleanly in CI/CD (`v4.2.2`, `v3.8.0-upi`, `v2.1.4`) with SHA-256 digest recorded in `changelog_transcoder_v4.txt` (for media services) or service release log.
- [ ] **Blocked Build Verification:** Confirm blocked/reverted builds (e.g., `v4.2.1-rc2`) are permanently quarantined in the artifact registry (`EM-0130`).
- [ ] **Zero Embedded Secrets:** Automated SAST and tarball scans confirm zero hardcoded API tokens, S3 credentials, or production database URIs inside SDK bundles (including `webrtc_sdk_v3_internal.tar.gz`).

### 2.2 Non-Production Bucket & Security Isolation Gate (`Cloud_Configuration_Standard.pdf` §4.2)
- [ ] **Bucket ACL Verification:** Confirm every S3 bucket touched by the release enforces `private` ACL (`BlockPublicAcls = true`).
- [ ] **No Production PII in Staging:** Verify zero production financial ledgers, payout exports, or unmasked creator KYC records exist inside non-production buckets.
- [ ] **`prod-sec-admin` Sign-Off:** Any external partner download link must use a 24h pre-signed URL or Zero-Trust VPN endpoint approved by an active `prod-sec-admin` holder (`EMP-002` or `EMP-015`). **Release Managers (`prod-release`) may NOT waive this gate without written executive risk acceptance (`Data_Breach_Response_Playbook.pdf`).**

### 2.3 QA Regression & Soak Testing Matrix
| Component / Project | Mandatory QA & Soak Gate | Target Acceptance Threshold | Responsible Owner |
| :--- | :--- | :--- | :--- |
| **RTMP Transcoder (`PRJ-03`)** | 48-hour continuous staging soak (450+ 1080p60 streams + forced disconnect churn every 10m) | Flat cgroup RSS (~1.42 GB), zero slab leak, zero `ERR_DROP_CONN` | `EMP-087`, `EMP-044` |
| **WebRTC SDK (`PRJ-04`)** | Chrome, macOS Safari & iOS Safari under 2% packet loss, 80ms jitter, Wi-Fi-to-5G handoff | 240–285ms glass-to-glass latency; < 600ms ABR recovery (`EM-0045`) | `EMP-033`, `EMP-012` |
| **UPI Settlement (`PRJ-11`)** | 50-batch sandbox dry-run (Partner 70/30, Affiliate 60/40, duplicate webhook idempotency) | 100% rupee/paise reconciliation accuracy; < 2s VPA check (`EM-0022`) | `EMP-017`, `EMP-022` |
| **DMCA Fingerprinting (`PRJ-06`)** | 10-day shadow-mode audio index scoring across 1,200 reference stems | < 0.5% false positive rate (observed < 0.3%); < 150ms p95 match (`EM-0068`) | `EMP-052`, `EMP-010` |
| **Sentiment Classifier (`PRJ-08`)** | Multi-lingual Hindi/Hinglish/Tamil evaluation slice | >= 90% F1; deterministic phishing URL separation (`EM-0092`) | `EMP-119`, `EMP-026` |
| **iOS PiP Player (`PRJ-09`)** | 2-hour TestFlight background soak | >= 99.9% crash-free sessions (`SL-0570`, `SL-0613`) | `EMP-033`, `EMP-023` |

---

## 3. Canary Rollout & Production Cutover Procedure

1. **Maintenance Window Alignment:** Schedule stateful/media upgrades during low-traffic UTC maintenance windows (01:00–05:00 UTC or approved staggered drain).
2. **Sequential Node Promotion (Mumbai RTMP POP):**
   - Step 1: Drain & upgrade single canary host (`ingest-bom-01` or designated canary) -> observe **6 hours** prime-time production telemetry (`EM-0130`).
   - Step 2: Roll sequentially across `ingest-bom-02`, `ingest-bom-04`, and `ingest-bom-03` with graceful BGP drain.
3. **Observability Watchlist:**
   - Monitor `#infra-alerts` and Grafana dashboards for cgroup RSS (< 75%), p95 chat WebSocket latency (< 50ms), and HTTP 5xx rates (< 0.05%).
4. **Anti-Fraud Flag Guard:** Confirm `gifting_velocity_breaker=true` (> ₹25,000 / 10 min) remains enabled across all payment and gifting endpoints post-deploy.

---

## 4. Rollback & Post-Deploy Sign-Off

- Keep previous stable container digest (`v4.1.8` / `v4.2.2`) pinned in Kubernetes manifests for < 3-minute rollback.
- Post deployment status summary in `#eng-staging` and `eng-release@mwi.in` (`EM-0054`, `EM-0165`).
- Archive soak flamegraphs and Prometheus snapshots in Confluence upon completion (`SL-0622`).


---

## 5. Cross-Functional Sign-Off & Change Freeze Windows

| Release Window | Scope / Freeze Policy | Required Sign-Offs |
| :--- | :--- | :--- |
| **Nov 8 – Nov 15, 2026** | `PRJ-04` WebRTC SDK Demo API surface freeze (`SL-0260`) | `EMP-022` (Vikram Mehta), `EMP-033` (Esha Purohit) |
| **Nov 14 – Nov 18, 2026** | `PRJ-07` Diwali Festive Promo production change freeze (P0 hotfixes only) | `EMP-002` (Meera Krishnan), `EMP-015` (Kabir Deshmukh) |
| **Nov 20 – Nov 25, 2026** | `PRJ-03` Transcoder `v4.2.2` sequential Mumbai POP rollout (`EM-0091`, `EM-0165`) | `EMP-015` (Kabir Deshmukh), `EMP-087` (Ananya Rao) |

### 5.1 Post-Deployment Verification Checklist (T+24 Hours)
- [ ] Confirm zero `ERR_DROP_CONN` spikes or `ExitCode 137` container restarts in `rtmp_ingest.log`.
- [ ] Confirm zero unauthorized `PUT_BUCKET_ACL` or external `GET_OBJECT` hits in `cloud_acl_audit.json`.
- [ ] Confirm `payment_gateway.csv` webhook 5xx rate < 0.05% and no new `PG_ERR_5011` retry backlogs.
- [ ] Confirm `gifting_velocity_breaker=true` (> ₹25,000 / 10 min) active in Trust & Safety production config.
- [ ] Update project tracker status (`COMPLETED` / `ACTIVE` / `DELAYED`) in `mwi_enterprise.db` (`projects` table).
